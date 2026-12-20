// The cinematic reel, laid over your relit recording. mira/cinema.py plans the scenes and captions.
//   talk   just you           cards  pictures arriving one by one around you     source  a paper clipping
//   paper  a cream page       art    one picture filling the screen
import React from "react";
import { AbsoluteFill, Audio, Img, OffthreadVideo, interpolate, spring, staticFile, useCurrentFrame } from "remotion";

const hand = "'Ink Free', 'Segoe Print', cursive";
const serif = "Garamond, Georgia, serif";
const PAPER = "#f5f2e9", INK = "#191714", CRIMSON = "#9b0f2e", GOLD = "#ffd257";
const clamp = { extrapolateLeft: "clamp", extrapolateRight: "clamp" };
const pop = (f, at) => spring({ frame: f - at, fps: 30, config: { damping: 15, stiffness: 160 } });
const filmic = "saturate(0.86) contrast(1.06) sepia(0.12)";

// Where up to three cards sit around your head: x, y, width, height, turn.
const SPOTS = [[50, 300, 470, 390, -2], [580, 200, 450, 540, 2], [220, 60, 380, 300, -1]];

const Card = ({ src, at, spot }) => {
  const f = useCurrentFrame(); const p = pop(f, at);
  const [x, y, w, h, turn] = spot;
  return (
    <div style={{ position: "absolute", left: x, top: y + Math.sin((f - at) / 26) * 5, width: w, height: h,
      opacity: Math.min(p * 1.6, 1), transform: `scale(${0.86 + 0.14 * p}) rotate(${turn}deg)`,
      background: "#efe9dc", padding: 7, boxShadow: "0 22px 48px rgba(0,0,0,0.55)" }}>
      <Img src={staticFile(src)} style={{ width: "100%", height: "100%", objectFit: "cover", filter: filmic }} />
    </div>
  );
};

const Paper = ({ scene, caption }) => {
  const f = useCurrentFrame(); const t = f - scene.from;
  const p = pop(f, scene.from + (scene.number ? 20 : 3));
  const zoom = 1 + t / 1400;
  return (
    <AbsoluteFill style={{ background: PAPER }}>
      {scene.number && t < 20 ? (
        <AbsoluteFill style={{ alignItems: "center", justifyContent: "center", fontFamily: hand, fontSize: 620,
          fontWeight: 700, color: PAPER, WebkitTextStroke: `9px ${INK}`, textShadow: `14px 16px 0 ${INK}`,
          transform: `scale(${0.8 + 0.2 * pop(f, scene.from)})` }}>{scene.number}</AbsoluteFill>
      ) : (
        <>
          <div style={{ position: "absolute", left: 170, top: 330, width: 740, height: 860, opacity: p,
            transform: `scale(${(0.94 + 0.06 * p) * zoom})`, boxShadow: "0 18px 40px rgba(40,30,10,0.18)" }}>
            <Img src={staticFile(scene.pictures[0])} style={{ width: "100%", height: "100%", objectFit: "cover",
              filter: "grayscale(1) contrast(1.15)" }} />
          </div>
          <Words caption={caption} top={1290} colour={INK} key_={CRIMSON} size={92} shadow="none" />
        </>
      )}
    </AbsoluteFill>
  );
};

// The whole picture in the middle, slowly coming closer, over a soft dark copy of itself.
const Art = ({ scene }) => {
  const f = useCurrentFrame(); const t = (f - scene.from) / Math.max(scene.to - scene.from, 1);
  const src = staticFile(scene.pictures[0]);
  return (
    <AbsoluteFill style={{ overflow: "hidden", background: "#000" }}>
      <Img src={src} style={{ width: "100%", height: "100%", objectFit: "cover", transform: "scale(1.2)",
        filter: "blur(38px) brightness(0.38) saturate(0.9)" }} />
      <AbsoluteFill style={{ alignItems: "center", justifyContent: "center", paddingBottom: 220 }}>
        <Img src={src} style={{ width: 1010, height: 1100, objectFit: "cover", objectPosition: `${35 + 45 * t}% 50%`, transform: `scale(${1 + 0.05 * t})`,
          filter: filmic, boxShadow: "0 30px 80px rgba(0,0,0,0.65)" }} />
      </AbsoluteFill>
    </AbsoluteFill>
  );
};

const Source = ({ scene }) => {
  const f = useCurrentFrame(); const p = pop(f, scene.from + 4); const proof = scene.proof;
  return (
    <div style={{ position: "absolute", left: 90, top: 150, width: 820, background: PAPER, color: INK,
      padding: "34px 40px", boxShadow: "0 26px 55px rgba(0,0,0,0.55)", opacity: Math.min(p * 1.5, 1),
      transform: `translateY(${(1 - p) * -90}px) rotate(-1.5deg)` }}>
      <div style={{ fontFamily: "'Segoe UI', sans-serif", fontSize: 26, letterSpacing: 3, color: "#7a7366" }}>
        {[proof.publisher, proof.date].filter(Boolean).join("  \u2022  ").toUpperCase()}</div>
      <div style={{ fontFamily: serif, fontWeight: 700, fontSize: proof.title.length > 90 ? 46 : 56, lineHeight: 1.14,
        margin: "14px 0 18px", display: "-webkit-box", WebkitBoxOrient: "vertical", WebkitLineClamp: 3,
        overflow: "hidden" }}>{proof.title}</div>
      <span style={{ fontFamily: hand, fontWeight: 700, fontSize: 36,
        color: proof.stamp === "VERIFIED" ? "#1f6b45" : CRIMSON }}>{proof.stamp.toLowerCase()}</span>
    </div>
  );
};

// A short phrase, each word appearing as it is said.
const Words = ({ caption, top, colour, key_, size, shadow }) => {
  const f = useCurrentFrame();
  if (!caption) return null;
  return (
    <div style={{ position: "absolute", top, left: 80, right: 80, display: "flex", flexWrap: "wrap",
      justifyContent: "center", alignItems: "baseline", columnGap: 24, fontFamily: hand, fontWeight: 700,
      textShadow: shadow }}>
      {caption.words.map((w, i) => (
        <span key={i} style={{ fontSize: w.key ? size * 1.3 : size, lineHeight: 1.25, color: w.key ? key_ : colour,
          opacity: interpolate(f - w.at, [-1, 3], [0, 1], clamp),
          transform: `translateY(${interpolate(f - w.at, [-1, 5], [16, 0], clamp)}px)`, display: "inline-block" }}>
          {w.text.toLowerCase()}</span>
      ))}
    </div>
  );
};

export const Cinema = ({ video, scenes, captions }) => {
  const f = useCurrentFrame();
  const scene = scenes.find((s) => f >= s.from && f < s.to) || scenes[scenes.length - 1];
  const caption = captions.find((c) => f >= c.from && f < c.to);
  const length = scene.to - scene.from;
  const push = 1 + Math.max(f - scene.from, 0) / 2600 + (scene.kind === "talk" ? 0.05 : 0);
  return (
    <AbsoluteFill style={{ background: "#000" }}>
      <Audio src={staticFile(video)} />
      <OffthreadVideo muted src={staticFile(video)} style={{ width: "100%", height: "100%", objectFit: "cover",
        transform: `scale(${push})`, transformOrigin: "50% 55%" }} />
      {scene.kind === "cards" && scene.pictures.map((src, i) => (
        <Card key={src} src={src} spot={scene.pictures.length === 1 ? [230, 150, 620, 560, -1.5] : SPOTS[i]}
          at={scene.from + Math.round((i + 0.25) * Math.min(length / (scene.pictures.length + 1), 22))} />))}
      {scene.kind === "source" && <Source scene={scene} />}
      {scene.kind === "art" && <Art scene={scene} />}
      {scene.kind === "paper"
        ? <Paper scene={scene} caption={caption} />
        : <Words caption={caption} top={1520} colour="#fffdf6" key_={GOLD} size={78}
            shadow="0 3px 6px rgba(0,0,0,0.9), 0 0 26px rgba(0,0,0,0.6)" />}
    </AbsoluteFill>
  );
};
