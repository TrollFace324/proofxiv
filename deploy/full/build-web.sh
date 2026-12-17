#!/bin/sh
set -eu
cd /out
tar -xzf /input/standalone.tar.gz
test -s server.js
tar -xzOf /input/proofxiv-src.tar.gz web/package-lock.json > /web-lock.json
if [ -d /previous/node_modules/@img ]; then
  # In-place Full update only. Lockfile and base image must match exactly.
  mkdir -p node_modules/@img
  for package in sharp-libvips-linuxmusl-x64 sharp-linuxmusl-x64 sharp-wasm32; do
    cp -R "/previous/node_modules/@img/$package" node_modules/@img/
    node -e 'const p="node_modules/@img/"+process.argv[1]; if (require("./"+p+"/package.json").version !== require("/web-lock.json").packages[p].version) process.exit(1)' "$package"
  done
else
  node --max-old-space-size=48 /input/install-native.cjs
fi
node -e 'console.log("libvips", require("sharp").versions.vips)'
node --max-old-space-size=56 <<'JS'
const fs = require("node:fs");
const site = process.env.PX_SITE, files = process.env.PX_FILES;
const valid = /^(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$/;
const a = "pxsite-3f22268.invalid", b = "pxfiles-3f22268.invalid";
if (site === files || [site,files].some(x => !x || !valid.test(x) || x.length > 253 || x.endsWith(".invalid"))) {
  throw Error("Two distinct valid hostnames required");
}
let server = 0, client = 0;
function configure(dir) {
  for (const entry of fs.readdirSync(dir,{withFileTypes:true})) {
    if (entry.name === "node_modules" || entry.isSymbolicLink()) continue;
    const path = dir + "/" + entry.name;
    if (entry.isDirectory()) { configure(path); continue; }
    if (!entry.isFile()) continue;
    const bytes = fs.readFileSync(path);
    if (!bytes.includes(a) && !bytes.includes(b)) continue;
    const text=bytes.toString("utf8");
    if (!Buffer.from(text).equals(bytes)) throw Error("Unexpected binary template " + path);
    fs.writeFileSync(path, text.replaceAll(a,site).replaceAll(b,files));
    if(path.startsWith("./.next/static/")) client++; else server++;
  }
}
configure(".");
if(!server || !client) throw Error("Domain templates missing");
console.log("Configured",server,"server files and",client,"client files");
JS
printf 'Web install peak (bytes) '
cat /sys/fs/cgroup/memory.peak
touch /out/.ready
