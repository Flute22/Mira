// node motion.mjs job.json  -  renders the motion reel. The job: {publicDir, output, props}.
import fs from "fs";
import path from "path";
import { fileURLToPath } from "url";
import { bundle } from "@remotion/bundler";
import { selectComposition, renderMedia } from "@remotion/renderer";

const here = path.dirname(fileURLToPath(import.meta.url));
const job = JSON.parse(fs.readFileSync(process.argv[2], "utf-8"));
const serveUrl = await bundle({ entryPoint: path.join(here, "src", "index.jsx"), publicDir: job.publicDir });
const composition = await selectComposition({ serveUrl, id: job.id || "Motion", inputProps: job.props });
await renderMedia({ serveUrl, composition, inputProps: job.props, codec: "h264", crf: 20,
  outputLocation: job.output });
