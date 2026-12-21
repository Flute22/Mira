// The faceless reel: no presenter, only the voice over cinematic stock clips, pictures and motion graphics.
// mira/faceless.py plans the scenes and captions; video/motion.mjs renders them.
//   clip / photo / illustration   full-screen footage with a slow camera move and a film look
//   title                         an animated headline over a dimmed clip (or a moving colour field)
//   number                        one big number counting up
import React from "react";
import { AbsoluteFill, Audio, Img, OffthreadVideo, Sequence, interpolate, spring, staticFile, useCurrentFrame,
  useVideoConfig } from "remotion";

const heavy = "'Segoe UI Black', 'Segoe UI', Arial, sans-serif";
const GOLD = "#ffd257", INK = "#0b0d14";
const clamp = { extrapolateLeft: "clamp", extrapolateRight: "clamp" };
const pop = (f, at, damping = 14) => spring({ frame: f - at, fps: 30, config: { damping, stiffness: 150 } });
const film = "contrast(1.08) saturate(0.88) sepia(0.10) brightness(0.96)";
const FIELDS = [["#1c2a5e", "#5b2d75"], ["#123844", "#2f6a80"], ["#3a2413", "#7a4a1e"]];

// Slow camera moves, so a still picture never looks still.
const camera = (move, t) => {
  const zoom = move === "out" ? 1.16 - 0.12 * t : 1.04 + 0.12 * t;
  const x = move === "left" ? 3 - 6 * t : move === "right" ? -3 + 6 * t : 0;
  return `scale(${zoom}) translateX(${x}%)`;
};

const Footage = ({ scene, length, dim }) => {
  const f = useCurrentFrame();
  const t = Math.min(f / Math.max(length, 1), 1);
  const style = { width: "100%", height: "100%", objectFit: "cover", transform: camera(scene.move, t),
    filter: film + (dim ? " brightness(0.55) blur(1.5px)" : "") };
  if (!scene.src) {
    const [a, b] = FIELDS[scene.from % 3];
    return <AbsoluteFill style={{ background: `radial-gradient(circle at ${30 + 40 * t}% ${35 + 20 * t}%, ${b}, ${a} 70%)` }} />;
  }
  return scene.media === "video"
    ? <OffthreadVideo muted src={staticFile(scene.src)} style={style} />
    : <Img src={staticFile(scene.src)} style={style} />;
};

// The cinema look over every shot: warm and cool light, dark corners and a little film grain.
const Look = () => {
  const f = useCurrentFrame();
  return (
    <>
      <AbsoluteFill style={{ background: "linear-gradient(160deg, rgba(255,170,90,0.10), rgba(0,0,0,0) 45%, rgba(40,90,140,0.14))",
        mixBlendMode: "soft-light" }} />
      <AbsoluteFill style={{ background: "radial-gradient(ellipse at 50% 45%, rgba(0,0,0,0) 55%, rgba(0,0,0,0.62) 100%)" }} />
      <AbsoluteFill style={{ background: "linear-gradient(rgba(0,0,0,0.35), rgba(0,0,0,0) 18%, rgba(0,0,0,0) 62%, rgba(0,0,0,0.55))" }} />
      <AbsoluteFill style={{ opacity: 0.07, mixBlendMode: "overlay" }}>
        <svg width="100%" height="100%">
          <filter id="grain"><feTurbulence type="fractalNoise" baseFrequency="0.9" numOctaves="2" seed={f % 12} /></filter>
          <rect width="100%" height="100%" filter="url(#grain)" />
        </svg>
      </AbsoluteFill>
    </>
  );
};

// One shot: it fades and sharpens in over the shot before it, with a soft flash of light.
const Shot = ({ scene, length, overlap, first }) => {
  const f = useCurrentFrame();
  const fadeIn = first ? 1 : interpolate(f, [0, overlap], [0, 1], clamp);
  const blur = first ? 0 : interpolate(f, [0, overlap], [14, 0], clamp);
  const flash = first ? 0 : interpolate(f, [0, overlap / 2, overlap], [0, 0.22, 0], clamp);
  const dim = scene.kind === "title" || scene.kind === "number";
  return (
    <AbsoluteFill style={{ opacity: fadeIn, filter: blur ? `blur(${blur}px)` : undefined, overflow: "hidden",
      background: INK }}>
      <Footage scene={scene} length={length} dim={dim} />
      <Look />
      {scene.kind === "title" && scene.headline && <Headline text={scene.headline} keyword={scene.keyword} at={overlap / 2} />}
      {scene.kind === "number" && <Count scene={scene} at={overlap / 2} />}
      {scene.kind !== "title" && scene.kind !== "number" && scene.keyword && <Chip text={scene.keyword} at={overlap + 4} />}
      {scene.proof && <Proof proof={scene.proof} at={overlap + 6} />}
      <AbsoluteFill style={{ background: `rgba(255,214,150,${flash})`, mixBlendMode: "screen" }} />
    </AbsoluteFill>
  );
};

// A headline that lands word by word, the keyword in gold, with a line drawn under it.
const Headline = ({ text, keyword, at }) => {
  const f = useCurrentFrame();
  const words = text.toUpperCase().split(/\s+/).filter(Boolean);
  const size = Math.min(150, Math.floor(1900 / Math.max(text.length, 8)));
  const line = interpolate(f - at - words.length * 5, [0, 14], [0, 1], clamp);
  return (
    <AbsoluteFill style={{ alignItems: "center", justifyContent: "center", paddingBottom: 260 }}>
      <div style={{ width: 920, textAlign: "center", fontFamily: heavy, fontSize: size, lineHeight: 1.05,
        letterSpacing: 1, textShadow: "0 12px 40px rgba(0,0,0,0.6)" }}>
        {words.map((w, i) => {
          const p = pop(f, at + i * 5, 12);
          const isKey = keyword && w.replace(/[^\w%]/g, "") === keyword.toUpperCase().replace(/[^\w%]/g, "");
          return <span key={i} style={{ display: "inline-block", margin: "0 14px", color: isKey ? GOLD : "white",
            opacity: Math.min(p * 2, 1), transform: `translateY(${(1 - p) * 60}px) scale(${1.25 - 0.25 * p})` }}>{w}</span>;
        })}
      </div>
      <div style={{ marginTop: 30, height: 10, width: 520 * line, background: GOLD, borderRadius: 5,
        boxShadow: "0 0 30px rgba(255,210,87,0.6)" }} />
    </AbsoluteFill>
  );
};

// A number that counts up to its value and settles with a bounce.
const Count = ({ scene, at }) => {
  const f = useCurrentFrame();
  const match = String(scene.number).match(/^([^\d]*)([\d.,]+)(.*)$/);
  const p = pop(f, at, 11);
  let shown = scene.number;
  if (match) {
    const value = parseFloat(match[2].replace(/,/g, ""));
    const decimals = (match[2].split(".")[1] || "").length;
    const now = value * interpolate(f - at, [0, 24], [0, 1], { ...clamp, easing: (x) => 1 - Math.pow(1 - x, 3) });
    shown = match[1] + now.toLocaleString("en-IN", { minimumFractionDigits: decimals, maximumFractionDigits: decimals }) + match[3];
  }
  return (
    <AbsoluteFill style={{ alignItems: "center", justifyContent: "center", paddingBottom: 240, fontFamily: heavy }}>
      <div style={{ fontSize: shown.length > 7 ? 190 : 300, color: GOLD, transform: `scale(${0.6 + 0.4 * p})`,
        textShadow: "0 18px 60px rgba(0,0,0,0.65)" }}>{shown}</div>
      {scene.headline && <div style={{ marginTop: 10, fontSize: 64, color: "white", letterSpacing: 2,
        opacity: interpolate(f - at - 14, [0, 10], [0, 1], clamp) }}>{scene.headline.toUpperCase()}</div>}
    </AbsoluteFill>
  );
};

// The moment's keyword in a small label near the top.
const Chip = ({ text, at }) => {
  const f = useCurrentFrame(); const p = pop(f, at);
  return (
    <div style={{ position: "absolute", top: 210, left: 0, right: 0, display: "flex", justifyContent: "center" }}>
      <div style={{ fontFamily: heavy, fontSize: 44, color: INK, background: GOLD, padding: "10px 26px", borderRadius: 12,
        letterSpacing: 2, opacity: Math.min(p * 1.5, 1), transform: `translateY(${(1 - p) * -40}px) rotate(-2deg)`,
        boxShadow: "0 12px 30px rgba(0,0,0,0.45)" }}>{text.toUpperCase()}</div>
    </div>
  );
};

// Where a fact was reported, and how sure Mira's fact check was.
const Proof = ({ proof, at }) => {
  const f = useCurrentFrame(); const p = pop(f, at);
  return (
    <div style={{ position: "absolute", top: 320, left: 90, right: 90, background: "rgba(246,243,236,0.96)", color: INK,
      borderRadius: 26, padding: "24px 34px", fontFamily: "'Segoe UI', Arial, sans-serif",
      transform: `translateX(${(1 - p) * -1100}px)`, boxShadow: "0 20px 50px rgba(0,0,0,0.5)" }}>
      <div style={{ fontSize: 28, color: "#6b665c" }}>{[proof.publisher, proof.date].filter(Boolean).join("  \u2022  ")}</div>
      <div style={{ fontFamily: heavy, fontSize: proof.title.length > 80 ? 36 : 44, lineHeight: 1.15, margin: "8px 0 12px",
        display: "-webkit-box", WebkitBoxOrient: "vertical", WebkitLineClamp: 2, overflow: "hidden" }}>{proof.title}</div>
      <span style={{ background: proof.stamp === "VERIFIED" ? "#2e8b57" : "#c47a14", color: "white", fontWeight: 700,
        fontSize: 26, padding: "4px 14px", borderRadius: 8 }}>{proof.stamp}</span>
    </div>
  );
};

// Captions: each word pops in as it is said, the word being said in gold.
const Captions = ({ captions }) => {
  const f = useCurrentFrame();
  const c = captions.find((x) => f >= x.from && f < x.to);
  if (!c) return null;
  const now = c.words.reduce((n, w, i) => (f >= w.at ? i : n), -1);
  return (
    <div style={{ position: "absolute", top: 1330, left: 70, right: 70, display: "flex", flexWrap: "wrap",
      justifyContent: "center", columnGap: 22, fontFamily: heavy, textTransform: "uppercase" }}>
      {c.words.map((w, i) => {
        const p = interpolate(f - w.at, [-1, 4], [0, 1], clamp);
        return <span key={i} style={{ fontSize: i === now ? 92 : 84, lineHeight: 1.2, color: i === now || w.key ? GOLD : "white",
          opacity: p, transform: `translateY(${(1 - p) * 18}px)`, display: "inline-block",
          textShadow: "0 4px 10px rgba(0,0,0,0.9), 0 0 30px rgba(0,0,0,0.6)", WebkitTextStroke: "2px rgba(0,0,0,0.55)" }}>
          {w.text}</span>;
      })}
    </div>
  );
};

// A thin line across the top that fills as the video plays.
const Progress = () => {
  const f = useCurrentFrame(); const { durationInFrames } = useVideoConfig();
  return <div style={{ position: "absolute", top: 0, left: 0, height: 8, width: `${(100 * f) / durationInFrames}%`,
    background: GOLD, boxShadow: "0 0 18px rgba(255,210,87,0.7)" }} />;
};

export const Faceless = ({ audio, scenes, captions, overlap = 12 }) => (
  <AbsoluteFill style={{ background: INK }}>
    {audio && <Audio src={staticFile(audio)} />}
    {scenes.map((scene, i) => {
      const start = Math.max(scene.from - (i ? overlap : 0), 0);
      const length = scene.to - start + (i < scenes.length - 1 ? overlap : 0);
      return (
        <Sequence key={i} from={start} durationInFrames={Math.max(length, 1)}>
          <Shot scene={scene} length={length} overlap={i ? overlap : 0} first={i === 0} />
        </Sequence>
      );
    })}
    <Captions captions={captions} />
    <Progress />
  </AbsoluteFill>
);
