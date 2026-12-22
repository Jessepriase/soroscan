import { readdirSync, readFileSync, writeFileSync, unlinkSync } from "fs";
import { join, extname } from "path";
import { fileURLToPath } from "url";

const CJS_DIR = fileURLToPath(new URL("../dist/cjs", import.meta.url));

function walk(dir) {
  for (const entry of readdirSync(dir, { withFileTypes: true })) {
    const full = join(dir, entry.name);
    if (entry.isDirectory()) {
      walk(full);
    } else if (entry.isFile() && extname(entry.name) === ".js") {
      let src = readFileSync(full, "utf8");
      src = src.replace(/require\("(\.[^"]+)\.js"\)/g, 'require("$1.cjs")');
      const newPath = full.replace(/\.js$/, ".cjs");
      writeFileSync(newPath, src);
      unlinkSync(full);
    } else if (entry.isFile() && entry.name.endsWith(".d.ts")) {
      // The package is "type": "module", so a .d.ts under dist/cjs is
      // interpreted as an ESM declaration file. Renaming to .d.cts (and
      // rewriting relative specifiers to .cjs, which TypeScript resolves
      // back to .d.cts) makes the require() condition resolve to CJS types.
      let src = readFileSync(full, "utf8");
      src = src.replace(
        /(from\s+"|require\("|import\(")(\.[^"]+)\.js"/g,
        '$1$2.cjs"',
      );
      const newPath = full.replace(/\.d\.ts$/, ".d.cts");
      writeFileSync(newPath, src);
      unlinkSync(full);
    }
  }
}

walk(CJS_DIR);
console.log("✓ CJS output renamed to .cjs/.d.cts");
