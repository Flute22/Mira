// node stills.mjs job.json  -  renders every still in the job with one browser (much faster than one render each).
import { bundle } from "@remotion/bundler";
import { openBrowser, renderStill, selectComposition } from "@remotion/renderer";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";

const job = JSON.parse(fs.readFileSync(process.argv[2], "utf8"));
const serveUrl = await bundle({ entryPoint: path.resolve("src/index.jsx") });
const browser = await openBrowser("chrome");
try {
  const found = {};       // each design is looked up once; only its words change
  for (const id of new Set(job.map((s) => s.id))) {
    found[id] = await selectComposition({ serveUrl, id, puppeteerInstance: browser });
  }
  let next = 0;
  const worker = async () => {
    while (next < job.length) {
      const { id, props, output } = job[next++];
      await renderStill({ serveUrl, composition: { ...found[id], props }, inputProps: props, output,
        imageFormat: output.endsWith(".jpg") ? "jpeg" : "png", puppeteerInstance: browser });
    }
  };
  await Promise.all(Array.from({ length: Math.max(2, Math.floor(os.cpus().length / 3)) }, worker));
} finally {
  await browser.close({ silent: true });
}
