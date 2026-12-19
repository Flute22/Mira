// The "motion graphics" reel: your video with animated headlines, photos, source pop-ups and flash cuts.
// mira/framing.py plans the scenes and words; video/motion.mjs renders them.
import React from "react";
import { AbsoluteFill, Audio, Img, OffthreadVideo, interpolate, spring, staticFile, useCurrentFrame } from "remotion";

const serif = "Georgia, 'Times New Roman', serif";
const heavy = "'Segoe UI Black', 'Segoe UI', Arial, sans-serif";
const NAVY = "#101a3c", YELLOW = "#ffd23f";

const pop = (f, at, damping = 13) => spring({ frame: f - at, fps: 30, config: { damping, stiffness: 140 } });

const Me = ({ video, x, scale = 1 }) => (
  <OffthreadVideo muted src={staticFile(video)} style={{ width: "100%", height: "100%", objectFit: "cover",
    objectPosition: `${x}% 50%`, transform: `scale(${scale})`, filter: "saturate(1.08) contrast(1.06)" }} />
);
const Grid = () => (
  <AbsoluteFill style={{ background: `radial-gradient(circle at 50% 40%, #24367a, ${NAVY} 70%)` }}>
    <AbsoluteFill style={{ opacity: 0.16, backgroundImage:
      "linear-gradient(white 2px, transparent 2px), linear-gradient(90deg, white 2px, transparent 2px)",
      backgroundSize: "90px 90px" }} />
  </AbsoluteFill>
);
const Headline = ({ text, at, top }) => {
  const f = useCurrentFrame();
  const words = text.toUpperCase().split(/\s+/);
  const half = Math.ceil(words.length / 2);
  const lines = words.length > 1 ? [words.slice(0, half), words.slice(half)] : [words];
  const size = Math.min(170, Math.floor(1000 / (Math.max(...lines.map((l) => l.join(" ").length)) * 0.68)));
  return (
    <div style={{ position: "absolute", top, width: "100%", textAlign: "center", fontFamily: heavy }}>
      {lines.map((line, i) => {
        const p = pop(f, at + 5 + i * 9, 11);
        return <div key={i} style={{ fontSize: size, lineHeight: 1.08, color: i === lines.length - 1 ? YELLOW : "white",
          opacity: Math.min(p * 2, 1), transform: `scale(${1.6 - 0.6 * p})`,
          textShadow: "0 10px 40px rgba(0,0,0,0.55)" }}>{line.join(" ")}</div>;
      })}
    </div>
  );
};
const Poster = ({ src, at, x, turn }) => {
  const f = useCurrentFrame(); const p = pop(f, at);
  return <Img src={staticFile(src)} style={{ position: "absolute", left: x, top: 430 + Math.sin((f + x) / 14) * 12,
    width: 380, height: 430, objectFit: "cover", borderRadius: 18, border: "8px solid white",
    boxShadow: "0 24px 60px rgba(0,0,0,0.5)", transform: `scale(${p}) rotate(${turn}deg)` }} />;
};
const Note = ({ at, proof }) => {
  const f = useCurrentFrame(); const p = pop(f, at + 6);
  return (
    <div style={{ position: "absolute", top: 190, left: 70, width: 940, background: "rgba(246,246,250,0.98)",
      borderRadius: 36, padding: "34px 44px", boxShadow: "0 20px 50px rgba(0,0,0,0.45)", color: "#17171c",
      transform: `translateX(${(1 - p) * 1100}px)`, fontFamily: "'Segoe UI', Arial, sans-serif" }}>
      <div style={{ fontSize: 32, color: "#6b6b76" }}>{[proof.publisher, proof.date].filter(Boolean).join("  \u2022  ")}</div>
      <div style={{ fontFamily: heavy, fontSize: proof.title.length > 90 ? 42 : 52, lineHeight: 1.18,
        margin: "10px 0 18px", display: "-webkit-box", WebkitBoxOrient: "vertical", WebkitLineClamp: 3,
        overflow: "hidden" }}>{proof.title}</div>
      <span style={{ background: proof.stamp === "VERIFIED" ? "#2e8b57" : "#c47a14", color: "white", fontWeight: 700,
        fontSize: 30, padding: "6px 18px", borderRadius: 10 }}>{proof.stamp}</span>
    </div>
  );
};

// Your video as a framed card below the graphics, or nearly full screen.
const Card = ({ video, x, top, inset, from }) => {
  const f = useCurrentFrame(); const p = pop(f, from, 16);
  return (
    <div style={{ position: "absolute", top: p * top, left: p * inset, width: 1080 - p * 2 * inset,
      height: 1920 - p * top - p * (inset ? 80 : 0), overflow: "hidden", borderRadius: p * (inset ? 36 : 0),
      border: inset ? `${p * 8}px solid white` : "none", boxShadow: "0 30px 80px rgba(0,0,0,0.55)" }}>
      <Me video={video} x={x} />
    </div>
  );
};

const Scene = ({ scene, video, x }) => {
  const f = useCurrentFrame();
  const { kind, from, text, photos, proof } = scene;
  if (kind === "talk") {
    return <AbsoluteFill><Me video={video} x={x} scale={1 + (f - from) / 2400} />
      <AbsoluteFill style={{ background: "linear-gradient(transparent 60%, rgba(0,0,0,0.6))" }} /></AbsoluteFill>;
  }
  return (
    <AbsoluteFill>
      <Grid />
      {kind === "title" && <><Card video={video} x={x} top={640} inset={0} from={from - 30} />
        <Headline text={text} at={from} top={170} /></>}
      {kind === "photos" && <><Card video={video} x={x} top={900} inset={120} from={from} />
        {photos.map((src, i) => <Poster key={src} src={src} at={from + 6 + i * 12}
          x={photos.length === 1 ? 350 : 90 + i * 520} turn={i ? 7 : -7} />)}
        {text ? <Headline text={text} at={from + 8} top={90} /> : null}</>}
      {kind === "source" && <><Card video={video} x={x} top={900} inset={120} from={from} />
        <Note at={from} proof={proof} /></>}
    </AbsoluteFill>
  );
};

const Word = ({ words }) => {
  const f = useCurrentFrame();
  const now = words.find((w) => f >= w.from && f < w.to);
  if (!now) return null;
  const p = pop(f, now.from, 14);
  return <div style={{ position: "absolute", bottom: 150, width: "100%", textAlign: "center" }}>
    <span style={{ display: "inline-block", fontFamily: now.key ? heavy : serif, fontSize: now.key ? 120 : 82,
      color: now.key ? YELLOW : "white", textShadow: "0 4px 24px rgba(0,0,0,0.9)",
      transform: `translateY(${(1 - p) * 30}px)`, opacity: Math.min(p * 2, 1) }}>{now.text}</span></div>;
};

export const Motion = ({ video, x, scenes, words }) => {
  const f = useCurrentFrame();
  const scene = scenes.find((s) => f >= s.from && f < s.to) || scenes[scenes.length - 1];
  const near = Math.min(999, ...scenes.slice(1).map((s) => Math.abs(f - s.from)));
  const shake = near < 4 ? (4 - near) * 14 * (f % 2 ? 1 : -1) : 0;
  return (
    <AbsoluteFill style={{ background: NAVY }}>
      <Audio src={staticFile(video)} />
      <AbsoluteFill style={{ transform: `translateX(${shake}px)`,
        filter: near < 3 ? "hue-rotate(40deg) saturate(1.8)" : "none" }}>
        <Scene scene={scene} video={video} x={x} />
      </AbsoluteFill>
      <Word words={words} />
      <AbsoluteFill style={{ background: "white", opacity: interpolate(near, [0, 4], [0.7, 0],
        { extrapolateLeft: "clamp", extrapolateRight: "clamp" }) }} />
    </AbsoluteFill>
  );
};
