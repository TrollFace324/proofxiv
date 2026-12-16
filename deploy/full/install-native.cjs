// Fetch the same optional packages that npm selected for the release's Alpine build.
// Check the tarball against the checked-in lockfile before unpacking it. No lifecycle scripts.
"use strict";
const fs = require("node:fs");
const https = require("node:https");
const crypto = require("node:crypto");
const { pipeline } = require("node:stream/promises");
const { execFileSync } = require("node:child_process");
const { setTimeout: delay } = require("node:timers/promises");
const { packages } = JSON.parse(fs.readFileSync("/web-lock.json", "utf8"));

async function install(name) {
  const dir = "node_modules/@img/" + name;
  const pkg = packages[dir];
  if (!pkg || !pkg.resolved.startsWith("https://registry.npmjs.org/@img/" + name + "/-/") ||
      !pkg.integrity.startsWith("sha512-")) throw Error("Invalid lock entry for " + name);
  const file = "/" + name + ".tgz";
  for (let attempt = 1; attempt <= 3; attempt++) {
    try {
      const response = await new Promise((resolve, reject) => {
        const request = https.get(pkg.resolved, resolve);
        request.setTimeout(45000, () => request.destroy(Error("Download timed out")));
        request.on("error", reject);
      });
      if (response.statusCode !== 200) {
        response.resume();
        throw Error("npm returned HTTP " + response.statusCode);
      }
      const hash = crypto.createHash("sha512");
      response.on("data", chunk => hash.update(chunk));
      await pipeline(response, fs.createWriteStream(file));
      if ("sha512-" + hash.digest("base64") !== pkg.integrity) throw Error("SHA-512 mismatch");
      break;
    } catch (error) {
      if (attempt === 3) throw error;
      await delay(1000 * attempt);
    }
  }
  fs.mkdirSync(dir, {recursive: true});
  execFileSync("tar", ["-xzf", file, "-C", dir, "--strip-components=1", "--no-same-owner"]);
  fs.unlinkSync(file);
  console.log("Verified", name, pkg.version);
}

(async () => {
  for (const name of ["sharp-libvips-linuxmusl-x64", "sharp-linuxmusl-x64", "sharp-wasm32"]) {
    await install(name);
  }
})().catch(error => { console.error(error.message); process.exitCode = 1; });
