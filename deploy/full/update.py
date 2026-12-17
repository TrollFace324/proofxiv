"""In-place Full 1.0 -> 1.1 update. The two releases share schema, dependencies and images.

Run from the installed Full directory via the pinned install.sh. We never source the
site's .env, attach a second database, or write new code into a running volume.
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import secrets
import shutil
import signal
import stat
import subprocess
import sys
import tarfile
import tempfile
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path.cwd().resolve()
KIT = Path(__file__).resolve().parent
POINTER = ROOT / ".px-update"
OLD_SOURCE = "e7d017312691a2466d2d98be1afc66c284d373edb5509629ae50186d66397e4a"
OLD_MANIFEST = "2e684396476a45e2882ca727dcd321b9da7963b3e7a87065af6dab959167d93c"
SERVICES = ("postgres", "api", "jobs", "web", "caddy")
DATA = ("pgdata", "files", "tls")
CODE = ("python", "web")
PAYLOAD = ("proofxiv-src.tar.gz", "standalone.tar.gz", "build-web.sh", "files.sha256")
CONFIG = (".env", ".built", "images.env", "Caddyfile", "compose.yaml", "px.sh", *PAYLOAD)
OPTIONAL = ("compose.override.yaml", ".previous", ".use-slice", "slice.yaml")
MANAGED = ("compose.yaml", "px.sh", *PAYLOAD)
MOUNTS = {
    "postgres": {"/var/lib/postgresql/data": "pgdata"},
    "api": {"/data": "files", "/opt/px": "python"},
    "jobs": {"/data": "files", "/opt/px": "python"},
    "web": {"/app": "web"},
    "caddy": {"/data": "tls"},
}
MIB = 1024 * 1024


def require(ok, message):
    if not ok:
        raise RuntimeError(message)


def output(*args):
    return subprocess.check_output(args, text=True).strip()


def run(*args):
    subprocess.run(args, check=True, stdin=subprocess.DEVNULL)


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def hashes():
    return {name: digest(ROOT / name) for name in CONFIG + OPTIONAL if (ROOT / name).is_file()}


def dc(file="compose.yaml"):
    project = (
        Path(".previous").read_text().strip() if Path(".previous").exists() else "proofxivfull"
    )
    require(project in {"proofxivfull", "proofxivcompact", "proofxiv1g"}, "Неизвестный проект.")
    cmd = [
        "docker",
        "compose",
        "--project-name",
        project,
        "--project-directory",
        str(ROOT),
        "--env-file",
        "images.env",
        "--env-file",
        ".env",
        "-f",
        str(file),
    ]
    if Path("compose.override.yaml").is_file():
        cmd += ["-f", "compose.override.yaml"]
    if Path(".use-slice").is_file():
        cmd += ["-f", "slice.yaml"]
    return cmd


def config(file="compose.yaml"):
    # Do not log or persist the expanded Compose environment.
    return json.loads(output(*dc(file), "config", "--format", "json"))


def volume_names(cfg):
    return {key: cfg["volumes"][key]["name"] for key in DATA + CODE}


def ports(service):
    return sorted(
        (p.get("host_ip", ""), str(p["published"]), str(p["target"]), p["protocol"])
        for p in service.get("ports", [])
    )


def inspect_stack(cfg):
    names = volume_names(cfg)
    require(len(set(names.values())) == 5, "Тома проекта должны быть раздельными.")
    require(set(cfg["services"]) == set(SERVICES), "Неожиданный набор сервисов в Compose.")
    ids = {}
    for service in SERVICES:
        expected = cfg["services"][service]
        cid = output(*dc(), "ps", "-q", service)
        require(cid and "\n" not in cid, f"Нужен один работающий контейнер {service}.")
        actual = json.loads(output("docker", "inspect", cid))[0]
        labels = actual["Config"]["Labels"]
        require(
            labels["com.docker.compose.project.working_dir"] == str(ROOT),
            f"Контейнер {service} собран из другой папки.",
        )
        require(
            actual["State"].get("Health", {}).get("Status", "healthy") == "healthy",
            f"Сервис {service} пока не готов.",
        )
        require(
            actual["Image"]
            == output("docker", "image", "inspect", "-f", "{{.Id}}", expected["image"]),
            f"Образ {service} отличается от запущенного.",
        )
        bindings = actual["HostConfig"]["PortBindings"] or {}
        exposed = sorted(
            (p["HostIp"], p["HostPort"], *target.split("/"))
            for target, pairs in bindings.items()
            for p in pairs
        )
        require(
            exposed == ports(expected),
            f"Порты {service} отличаются. Проверь compose.override.yaml.",
        )
        mounts = {m["Destination"]: m.get("Name") for m in actual["Mounts"]}
        expected_mounts = {
            m["target"]: m.get("source")
            for m in expected.get("volumes", [])
            if m["type"] == "volume"
        }
        for path, key in MOUNTS[service].items():
            require(
                expected_mounts.get(path) == key and mounts.get(path) == names[key],
                f"Нестандартное подключение {path} в {service}.",
            )
        if service in {"api", "jobs", "caddy", "postgres"}:
            data = "/var/lib/postgresql/data" if service == "postgres" else "/data"
            require(
                not any(p.startswith(data + "/") for p in mounts),
                f"Дополнительный том внутри {data} в {service}. Проверь его отдельно.",
            )
        live = dict(s.split("=", 1) for s in actual["Config"]["Env"] if "=" in s)
        require(
            all(live.get(k) == v for k, v in expected.get("environment", {}).items()),
            f"Настройки {service} на диске и в контейнере расходятся.",
        )
        ids[service] = cid
    return ids


def identity(ids):
    """Compare the live PostgreSQL cluster, database and public identity without logging keys."""
    db = output(
        "docker",
        "exec",
        ids["postgres"],
        "psql",
        "-XAt",
        "-U",
        "proofxiv",
        "-c",
        "SELECT system_identifier, oid FROM pg_control_system(), pg_database "
        "WHERE datname = current_database()",
    )
    card = output(
        "docker",
        "exec",
        ids["api"],
        "python",
        "-c",
        "import json, urllib.request; "
        "opener = urllib.request.build_opener(urllib.request.ProxyHandler({})); "
        "card = json.load(opener.open('http://127.0.0.1:8000/.well-known/proofxiv', timeout=20)); "
        "print(json.dumps([card[k] for k in ('name','base_url','owner_keys','federation_key')], "
        "sort_keys=True))",
    )
    require(db and card, "Не удалось проверить базу и идентификаторы экземпляра.")
    return hashlib.sha256(f"{db}\n{card}".encode()).hexdigest()


def check_sources():
    require(
        digest(Path("proofxiv-src.tar.gz")) == OLD_SOURCE,
        "Ожидается исходная установка Full 1.0.0. Другая версия не изменена.",
    )
    require(digest(Path("files.sha256")) == OLD_MANIFEST, "Изменён манифест сборки Full 1.0.0.")
    run("sha256sum", "--check", "--quiet", "files.sha256")
    for name in (
        "images.env",
        "requirements.txt",
        "install-native.cjs",
        "build.sh",
        "build-api.sh",
    ):
        require(
            digest(Path(name)) == digest(KIT / name), f"Изменён {name}. Требуется отдельная сборка."
        )

    # Refuse to reuse a virtualenv or to offer code-only rollback after schema changes.
    def fixed_files(path):
        with tarfile.open(path) as archive:
            return {
                m.name: hashlib.sha256(archive.extractfile(m).read()).digest()
                for m in archive
                if m.isfile() and not m.name.startswith(("server/src/", "web/src/"))
            }

    require(
        fixed_files("proofxiv-src.tar.gz") == fixed_files(KIT / "proofxiv-src.tar.gz"),
        "Миграции, протокол или зависимости изменились. Обновление остановлено.",
    )


def plan(cfg, names):
    """Keep local edits, including a locally maintained Caddyfile and port mappings."""
    original = Path("compose.yaml").read_text()
    anchor = "      - jit=off\n"
    require(
        original.count(anchor) == 1 and "default_statistics_target" not in original,
        "Нестандартные параметры PostgreSQL. Проверь compose.yaml.",
    )
    text = original.replace(anchor, anchor + "      - -c\n      - default_statistics_target=20\n")
    for key in CODE:
        old = 'name: "${PX_STACK:-${COMPOSE_PROJECT_NAME}}_' + key + '"'
        require(text.count(old) == 1, f"Нестандартный том {key}.")
        text = text.replace(old, f'name: "{names[key]}"')
    destination = KIT / "candidate.yaml"
    destination.write_text(text)
    candidate = config(destination)
    for key in CODE:
        require(candidate["volumes"][key]["name"] == names[key], f"Не удалось переключить {key}.")
        candidate["volumes"][key]["name"] = cfg["volumes"][key]["name"]
    pg = candidate["services"]["postgres"]["command"]
    require(
        pg[-2:] == ["-c", "default_statistics_target=20"], "Настройка PostgreSQL переопределена."
    )
    del pg[-2:]
    require(candidate == cfg, "Обновление затрагивает другие настройки Compose.")
    px = Path("px.sh").read_text()
    if "compose.override.yaml" not in px:
        anchor = 'compose=(docker compose --project-name "$project" --env-file images.env --env-file .env -f compose.yaml)\n'
        require(px.count(anchor) == 1, "Неизвестный способ запуска Compose в px.sh.")
        px = px.replace(
            anchor,
            anchor
            + "if [[ -f compose.override.yaml ]]; then compose+=(-f compose.override.yaml); fi\n",
        )
    return {
        "compose.yaml": text.encode(),
        "px.sh": px.encode(),
        **{name: (KIT / name).read_bytes() for name in PAYLOAD},
    }


def check_space(ids):
    db = int(
        output(
            "docker",
            "exec",
            ids["postgres"],
            "psql",
            "-XAt",
            "-U",
            "proofxiv",
            "-c",
            "select pg_database_size(current_database())",
        )
    )
    files = (
        sum(
            int(output("docker", "exec", ids[s], "du", "-sk", "/data").split()[0])
            for s in ("api", "caddy")
        )
        * 1024
    )
    need = db + files + 512 * MIB
    available = shutil.disk_usage(ROOT).free
    print(f"Оценка места с запасом {need // MIB} МиБ, свободно в каталоге {available // MIB} МиБ.")
    require(available >= need, "Мало места для резервной копии и новой сборки.")


def prepare_code(cfg, names, site, files):
    previous = volume_names(cfg)
    for key, service, limit in (("python", "api", "256m"), ("web", "web", "160m")):
        volume = names[key]
        require(
            volume not in output("docker", "volume", "ls", "-q").splitlines(), "Том уже существует."
        )
        run("docker", "volume", "create", "--label", "proofxiv.release=full-v1.1.0", volume)
        target = "/opt/px" if key == "python" else "/out"
        cmd = [
            "docker",
            "run",
            "--rm",
            "--network",
            "none",
            "--cpus=1",
            "--pids-limit=160",
            "--memory",
            limit,
            "--memory-swap",
            limit,
            "--cap-drop=ALL",
            "--security-opt",
            "no-new-privileges",
            "--mount",
            f"type=bind,src={KIT},dst=/input,readonly",
            "--mount",
            f"type=volume,src={previous[key]},dst=/previous,readonly",
            "--mount",
            f"type=volume,src={volume},dst={target},volume-nocopy",
        ]
        if Path(".use-slice").exists():
            cmd.append("--cgroup-parent=proofxiv.slice")
        image = cfg["services"][service]["image"]
        if key == "python":
            run(
                *cmd,
                image,
                "sh",
                "-ec",
                """
                test -f /previous/.ready
                test ! -e /opt/px/.ready
                cp -R /previous/. /opt/px/
                export PATH=/opt/px/bin:$PATH PIP_DISABLE_PIP_VERSION_CHECK=1
                site=$(python -c 'import sysconfig; print(sysconfig.get_path("purelib"))')
                test -f "$site/proofxiv_server/main.py"
                tar -xzf /input/proofxiv-src.tar.gz -C "$site" --strip-components=2 --no-same-owner server/src/proofxiv_server
                python -m compileall -q -f "$site/proofxiv_server"
                python -c 'from proofxiv_server.api.cache import MicroCache; assert hasattr(MicroCache, "_hit")'
                pip check
                proofxiv-server --help >/dev/null
            """,
            )
        else:
            run(
                *cmd,
                "-e",
                f"PX_SITE={site}",
                "-e",
                f"PX_FILES={files}",
                image,
                "sh",
                "-ec",
                "test -d /previous/node_modules/@img; test ! -e /out/.ready; sh /input/build-web.sh",
            )


def replace_file(name, data):
    dest = ROOT / name
    if dest.read_bytes() == data:
        return
    with tempfile.NamedTemporaryFile(dir=ROOT, delete=False) as tmp:
        tmp.write(data)
        tmp.flush()
        os.fchmod(tmp.fileno(), stat.S_IMODE(dest.stat().st_mode))
        os.fsync(tmp.fileno())
    os.replace(tmp.name, dest)


def start(names):
    cfg = config()
    require(volume_names(cfg) == names, "Имена томов расходятся с планом запуска.")
    output("docker", "volume", "inspect", *names.values())
    run(*dc(), "up", "-d", "--no-build", "--pull", "never", "--wait", "--wait-timeout", "300")
    return inspect_stack(cfg)


def check_context(state):
    require(
        state["path"] == str(ROOT) and state["docker"] == output("docker", "info", "-f", "{{.ID}}"),
        "Изменились каталог установки или Docker Engine.",
    )
    output("docker", "volume", "inspect", *state["previous"].values())


def rollback():
    require(
        POINTER.is_symlink() and POINTER.resolve().parent == ROOT, "Нет активной копии для отката."
    )
    backup = POINTER.resolve()
    state = json.loads((backup / "state.json").read_text())
    check_context(state)
    current = hashes()
    for name in MANAGED:
        require(
            current[name] in (state["before"][name], state["after"][name]),
            f"Изменён {name}. Автоматическая замена отменена.",
        )
        require(digest(backup / name) == state["before"][name], f"Копия {name} повреждена.")
    require(
        current.keys() == state["before"].keys()
        and all(h == state["before"][k] for k, h in current.items() if k not in MANAGED),
        "Настройки изменились после обновления. Сверь их с копией перед откатом.",
    )
    if any(current[k] != state["before"][k] for k in MANAGED):
        run(*dc(), "stop", "--timeout", "90")
        for name in MANAGED:
            replace_file(name, (backup / name).read_bytes())
    restored = start(state["previous"])
    require(identity(restored) == state["identity"], "После отката изменились база или ключи.")
    POINTER.unlink()
    print("Старая версия запущена на тех же томах. База и загруженные файлы не откатывались.")


def update(check_only):
    if POINTER.is_symlink():
        state = json.loads((POINTER / "state.json").read_text())
        check_context(state)
        require(
            (POINTER / "complete").is_file() and hashes() == state["after"],
            "Есть незавершённое обновление или изменённые настройки. Проверь .px-update и статус.",
        )
        require(
            identity(inspect_stack(config())) == state["identity"], "Изменились база или ключи."
        )
        print("Full 1.1.0 уже запущена. Изменений нет.")
        return
    require(not POINTER.exists(), "Путь .px-update уже занят.")
    require(all(Path(n).is_file() for n in CONFIG), "Нужна работающая сборка ProofXiv Full.")
    require(
        not any(Path(p).is_symlink() for p in MANAGED), "Нестандартные ссылки на файлы запуска."
    )
    require(not Path("compose.override.yml").exists(), "Проверь расширение compose.override.yaml.")
    require(not Path(".pending-upgrade").exists(), "Сначала заверши предыдущий переход.")
    require(
        os.access(ROOT, os.W_OK) and all(os.access(n, os.R_OK) for n in CONFIG),
        "Для обновления нужны чтение настроек и запись в папку установки.",
    )
    before = hashes()
    if before["files.sha256"] == digest(KIT / "files.sha256"):
        run("sha256sum", "--check", "--quiet", "files.sha256")
        inspect_stack(config())
        print("Full 1.1.0 уже установлена. Изменений нет.")
        return
    check_sources()
    cfg = config()
    previous = volume_names(cfg)
    require(
        previous["python"] == "proofxivfull_python" and previous["web"] == "proofxivfull_web",
        "Не найдены исходные тома кода Full 1.0.0.",
    )
    require(all(previous[k] == cfg["name"] + "_" + k for k in DATA), "Неизвестные тома данных.")
    require(
        output("docker", "info", "-f", "{{.Architecture}}") in {"x86_64", "amd64"},
        "Архив предназначен для x86-64.",
    )
    ids = inspect_stack(cfg)
    instance = identity(ids)
    env = cfg["services"]["caddy"]["environment"]
    site, files = env["PROOFXIV_DOMAIN"], env["PROOFXIV_FILES_DOMAIN"]
    require(
        Path(".built").read_text().strip() == f"{site} {files}",
        "Домены в .built и .env различаются.",
    )
    suffix = secrets.token_hex(4)
    names = {**previous, **{k: f"proofxivfull_110_{suffix}_{k}" for k in CODE}}
    edits = plan(cfg, names)
    check_space(ids)
    print(
        f"Проект {cfg['name']} · {site} · {files}. Проверены контейнеры, настройки, порты и тома."
    )
    if check_only:
        print("Можно обновлять Full 1.0.0 → 1.1.0. Контейнеры не останавливались.")
        return
    after = {**before, **{k: hashlib.sha256(v).hexdigest() for k, v in edits.items()}}
    state = {
        "path": str(ROOT),
        "docker": output("docker", "info", "-f", "{{.ID}}"),
        "previous": previous,
        "next": names,
        "identity": instance,
        "before": before,
        "after": after,
    }
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    backup = ROOT / f"backup-full-{stamp}-{suffix}"
    backup.mkdir(mode=0o700)
    (backup / ".gitignore").write_text("*\n")
    for name in before:
        shutil.copyfile(name, backup / name)
        require(digest(backup / name) == before[name], f"Во время проверки изменился {name}.")
    shutil.copyfile(KIT / "update.py", backup / "update.py")
    (backup / "state.json").write_text(json.dumps(state, indent=2))
    require(hashes() == before, "Настройки изменились во время проверки.")
    print(f"Папка резервной копии {backup}. Приостанавливаю запись.", flush=True)
    POINTER.symlink_to(backup.name, target_is_directory=True)
    try:
        run(*dc(), "stop", "--timeout", "90", "caddy", "web", "jobs", "api")
        run(
            "bash",
            str(KIT / "backup.sh"),
            str(backup),
            "--full",
            ids["postgres"],
            ids["api"],
            ids["caddy"],
        )
        print("Дамп, файлы и TLS сохранены. Подготавливаю новые тома кода.", flush=True)
        run(*dc(), "stop", "--timeout", "90", "postgres")
        prepare_code(cfg, names, site, files)
        check_context(state)
        require(hashes() == before, "Изменились настройки. Переключение отменено.")
        for name in MANAGED:
            replace_file(name, edits[name])
        require(hashes() == after, "Не совпали контрольные суммы настроек.")
        run("sha256sum", "--check", "--quiet", "files.sha256")
        active = start(names)
        require(
            identity(active) == instance, "После обновления изменились база или ключи экземпляра."
        )
        target = output(
            "docker",
            "exec",
            active["postgres"],
            "psql",
            "-XAt",
            "-U",
            "proofxiv",
            "-c",
            "show default_statistics_target",
        )
        require(target == "20", "PostgreSQL не применил настройку статистики.")
        run(
            "docker",
            "exec",
            active["api"],
            "python",
            "-c",
            "from proofxiv_server.api.cache import MicroCache; assert hasattr(MicroCache, '_hit')",
        )
        (backup / "complete").touch()
    except BaseException:
        print("Обновление прервано. Возвращаю предыдущую версию.", file=sys.stderr)
        try:
            rollback()
        except BaseException:
            print(
                "Проверь состояние проекта. Команда отката: python3 -I .px-update/update.py --rollback",
                file=sys.stderr,
            )
            raise
        raise
    print(f"Full 1.1.0 запущена. Защити копию {backup}, она содержит секреты.")
    print("Проверка сайта: bash px.sh check")
    print("Откат кода: python3 -I .px-update/update.py --rollback")


def main():
    os.umask(0o077)
    os.environ["PX_STACK"] = "proofxivfull"
    require(sys.version_info >= (3, 11), "Для обновления нужен Python 3.11+.")
    require(
        len(sys.argv) == 2 and sys.argv[1] in ("--check-update", "--update", "--rollback"),
        "Запусти install.sh --check-update, --update или --rollback.",
    )
    require(Path(".env").is_file() and Path("px.sh").is_file(), "Перейди в каталог ProofXiv Full.")
    with open(".px.lock", "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if sys.argv[1] == "--rollback":
            rollback()
        else:
            update(sys.argv[1] == "--check-update")


def interrupted(signum, frame):
    raise InterruptedError(f"Получен сигнал {signum}.")


if __name__ == "__main__":
    signal.signal(signal.SIGHUP, interrupted)
    signal.signal(signal.SIGTERM, interrupted)
    try:
        main()
    except BlockingIOError:
        sys.exit("В этой папке уже выполняется другая операция.")
    except subprocess.CalledProcessError as error:
        sys.exit(f"Сбой команды {error.cmd[0]} (код {error.returncode}).")
    except (RuntimeError, OSError, ValueError, KeyError) as error:
        sys.exit(f"Ошибка обновления. {error}")
