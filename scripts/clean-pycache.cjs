/* Remove Python bytecode before packing/publishing the npm tarball. */
const fs = require("node:fs");
const path = require("node:path");

function walk(dir) {
  for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
    const full = path.join(dir, entry.name);
    if (entry.isDirectory()) {
      if (entry.name === "__pycache__") {
        fs.rmSync(full, { recursive: true, force: true });
        continue;
      }
      if (entry.name === "node_modules" || entry.name === ".git" || entry.name === "dist") continue;
      walk(full);
    } else if (entry.name.endsWith(".pyc") || entry.name.endsWith(".pyo")) {
      fs.rmSync(full, { force: true });
    }
  }
}

walk(process.cwd());
console.log("removed Python bytecode from package source");
