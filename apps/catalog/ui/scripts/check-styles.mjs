import { readFileSync, readdirSync } from "node:fs";
import { join, relative } from "node:path";
import { fileURLToPath } from "node:url";

const src = fileURLToPath(new URL("../src/", import.meta.url));
const tokenFile = join(src, "styles", "tokens.css");
const declarations = /(?:^|(?<=[;{]))\s*([\w-]+)\s*:\s*([^;{}]+)/gm;
const hex = /#(?:[a-f\d]{8}|[a-f\d]{6}|[a-f\d]{4}|[a-f\d]{3})(?![\w-])/i;
const pixels = /(?:\d*\.\d+|\d+)px\b/i;
const colorFunction = /\b(?:rgba?|hsla?|hwb|lab|lch|oklab|oklch|color)\(/i;
const numericWeight = /(?:^|\s)\d/;
const failures = [];

function checkDirectory(directory) {
  for (const entry of readdirSync(directory, { withFileTypes: true })) {
    const file = join(directory, entry.name);
    if (entry.isDirectory()) checkDirectory(file);
    if (!entry.isFile() || !file.endsWith(".css") || file === tokenFile) continue;
    const css = readFileSync(file, "utf8").replace(/\/\*[\s\S]*?\*\//g, comment => comment.replace(/[^\n]/g, " "));
    for (const match of css.matchAll(declarations)) {
      const [, property, value] = match;
      const line = css.slice(0, match.index + match[0].indexOf(property)).split("\n").length;
      const location = `${relative(src, file)}:${line}`;
      if (hex.test(value) || colorFunction.test(value)) failures.push(`${location} Use a color token in ${property}.`);
      if (property.toLowerCase() === "font-weight" && numericWeight.test(value)) {
        failures.push(`${location} Use a font weight token in ${property}.`);
      }
      if (["font-size", "font"].includes(property.toLowerCase()) && pixels.test(value)) {
        failures.push(`${location} Use a font size token in ${property}.`);
      }
    }
  }
}

checkDirectory(src);
if (failures.length) {
  console.error(failures.join("\n"));
  process.exitCode = 1;
}
