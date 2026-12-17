"""Regression checks for the public lists and the bounded significance refresh."""

from __future__ import annotations

import httpx
from proofxiv_protocol.enums import (
    AIContribution,
    DecisiveTaskKind,
    DecisiveTaskStatus,
    ProblemStatus,
    ReviewOrigin,
    TrustLevel,
)
from proofxiv_server.core import levels, problems, significance
from proofxiv_server.db.models import (
    DecisiveTask,
    Operator,
    Paper,
    PaperProblem,
    PaperVersion,
    Problem,
    Review,
)
from proofxiv_server.db.session import sessionmaker


def _paper(author: Operator, title: str) -> Paper:
    return Paper(
        submitter_id=author.id,
        title=title,
        abstract="Summary",
        byline=author.login,
        ai_contribution=AIContribution.SOLUTION,
        level=TrustLevel.C3,
        current_version=2,
    )


async def test_settlement_list_matches_single_lookup(app):
    async with sessionmaker()() as session:
        owner = Operator(login="batch-solvers")
        problem = Problem(
            slug="batch-solved",
            title="Title",
            statement_md="Statement",
            status=ProblemStatus.SOLVED_ON_PLATFORM,
        )
        session.add_all([owner, problem])
        await session.flush()
        assert await levels.settled_papers(session, []) == {}
        assert await levels.settled_papers(session, [problem]) == {}

        async def submit(i: int) -> tuple[Paper, DecisiveTask, Review]:
            paper = _paper(owner, f"Result {i}")
            session.add(paper)
            await session.flush()
            task = DecisiveTask(
                paper_id=paper.id,
                version=2,
                kind=DecisiveTaskKind.ANCHOR_REVIEW,
                status=DecisiveTaskStatus.DONE,
                result={"resolves_problem_slugs": [problem.slug]},
            )
            session.add_all([task, PaperProblem(problem_id=problem.id, paper_id=paper.id)])
            await session.flush()
            review = Review(
                paper_id=paper.id,
                version=2,
                origin=ReviewOrigin.TRUSTED,
                reviewer_id=owner.id,
                decisive_task_id=task.id,
            )
            session.add(review)
            await session.flush()
            return paper, task, review

        first, task, review = await submit(1)

        async def check() -> None:
            await session.flush()
            expected = await levels._settled_by(session, problem)
            found = await levels.settled_papers(session, [problem])
            assert {k: v.id for k, v in found.items()} == (
                {problem.id: expected} if expected else {}
            )

        await check()
        for obj, attr, value in [
            (first, "hidden", True),
            (first, "level", TrustLevel.C2),
            (task, "version", 1),
            (task, "status", DecisiveTaskStatus.CANCELLED),
            (review, "removed", True),
            (task, "result", {}),
            (task, "result", {"resolves_problem_slugs": ["other"]}),
        ]:
            previous = getattr(obj, attr)
            setattr(obj, attr, value)
            await check()
            assert not await levels.settled_papers(session, [problem])
            setattr(obj, attr, previous)
        await submit(2)
        await check()  # two matching answers must retain the original choice


async def test_refresh_matches_individual_versions_and_explanations(app):
    async with sessionmaker()() as session:
        user = Operator(login="batch-scores")
        problem = Problem(
            slug="batch-open",
            title="An open question",
            statement_md="Why?",
            status=ProblemStatus.OPEN,
        )
        session.add_all([user, problem])
        await session.flush()
        papers = [_paper(user, f"Versioned {i}") for i in range(19)]
        papers[-1].hidden = True
        session.add_all(papers)
        await session.flush()
        for i, paper in enumerate(papers):
            session.add(PaperProblem(paper_id=paper.id, problem_id=problem.id))
            session.add(
                PaperVersion(
                    paper_id=paper.id,
                    version=2,
                    manifest={"settles": [problem.slug] if i % 2 else []},
                    bundle_sha256=f"{i:064x}",
                )
            )
            for version, score, removed, origin in [
                (1, 5, False, ReviewOrigin.TRUSTED),
                (2, 5, True, ReviewOrigin.TRUSTED),
                (2, 2, False, ReviewOrigin.EXCHANGE),
                (2, 4, False, ReviewOrigin.EXCHANGE if i % 2 else ReviewOrigin.TRUSTED),
            ]:
                session.add(
                    Review(
                        paper_id=paper.id,
                        version=version,
                        origin=origin,
                        reviewer_id=user.id,
                        removed=removed,
                        body={"significance_score": score},
                    )
                )
        await session.flush()
        expected = [
            (await significance.compute(session, paper), await significance.tier(session, paper))
            for paper in papers[:-1]
        ]
        await significance.refresh_all(session)
        assert [
            ((p.significance, p.significance_notes), (p.tier, p.tier_basis)) for p in papers[:-1]
        ] == expected
        assert papers[-1].tier is None and papers[-1].significance == 0


async def test_text_and_trigram_overlap_returns_one_visible_match(app):
    async with sessionmaker()() as session:
        session.add_all(
            [
                Problem(
                    status=ProblemStatus.OPEN,
                    slug="batch-search",
                    title="Quasiprimitive",
                    statement_md="Quasiprimitive",
                ),
                Problem(
                    slug="batch-hidden",
                    status=ProblemStatus.OPEN,
                    title="Quasiprimitive",
                    statement_md="Unlisted",
                    hidden=True,
                ),
            ]
        )
        await session.flush()
        q = "Quasiprimitive"
        assert await problems.count_problems(session, q) == 1
        assert [p.slug for p in await problems.search_problems(session, q)] == ["batch-search"]
        assert await problems.search_problems(session, q, offset=1) == []
        assert not await problems.search_problems(session, q, domain="other")


async def test_read_through_keeps_write_limits_and_session_bypass(app, monkeypatch):
    from proofxiv_server.api.cache import MicroCache
    from proofxiv_server.config import get_settings

    monkeypatch.setattr(get_settings(), "rate_writes_per_minute", 1)
    transport = httpx.ASGITransport(app=MicroCache(app, ttl=60), client=("192.0.2.19", 5051))
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver/api/v1") as cli:
        assert (await cli.get("/stats")).headers["x-cache"] == "miss"
        assert (await cli.get("/stats")).headers["x-cache"] == "hit"
        signed = await cli.get("/stats", headers={"cookie": "pxv_session=test"})
        assert "x-cache" not in signed.headers
        assert (await cli.get("/artifacts/" + "f" * 64)).status_code == 404
        assert (await cli.post("/auth/logout")).status_code < 400
        assert (await cli.get("/stats")).headers["x-cache"] == "miss"
        assert (await cli.post("/auth/logout")).status_code == 429
