// node clips.mjs job.json  -  renders the carousel's clip slides (SlideClip) as short MP4s for Instagram.
// The job: {publicDir, items: [{props, output}]}. The clips themselves are files in publicDir (props.clip).
// Every MP4 gets a silent sound track: Instagram's video checks expect one.
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { bundle } from "@remotion/bundler";
import { renderMedia, selectComposition } from "@remotion/renderer";

const here = path.dirname(fileURLToPath(import.meta.url));
const job = JSON.parse(fs.readFileSync(process.argv[2], "utf8"));
const serveUrl = await bundle({ entryPoint: path.join(here, "src", "index.jsx"), publicDir: job.publicDir });
for (const { props, output } of job.items) {
  const composition = await selectComposition({ serveUrl, id: "SlideClip", inputProps: props });
  await renderMedia({ serveUrl, composition, inputProps: props, codec: "h264", crf: 20, pixelFormat: "yuv420p",
    enforceAudioTrack: true, outputLocation: output });
}
