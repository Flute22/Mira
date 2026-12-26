// Soulnity pictures (1080 x 1350). mira/carousel.py fills in the words.
//   Slide   a minimal carousel slide, in three colour looks; with media="photo" a real photo (or, as SlideClip,
//           a short real video clip) sits in a rounded frame with its credit under it. A Soulnity book carousel
//           brings a `theme` (mira/book_theme.py: colours and font taken from the book's cover) in place of a look
//   Review  a one-picture book review, scrapbook style
import React from "react";
import { AbsoluteFill, Img, OffthreadVideo, staticFile } from "remotion";

// How long a clip slide runs, in seconds. mira/carousel_media.py CLIP_SECONDS cuts clips this long.
export const CLIP_SECONDS = 7;

const book = "Garamond, 'EB Garamond', Georgia, serif";
const sans = "'Segoe UI', Arial, sans-serif";
const LOOKS = {
  classic: { paper: "#f3f1ed", ink: "#161616", soft: "#8a8780", accent: "#a5502c" },
  sage: { paper: "#e6eadf", ink: "#1f2a20", soft: "#6f7d6c", accent: "#3d6b47" },
  night: { paper: "#17181c", ink: "#f2efe8", soft: "#8d8b86", accent: "#e2a84b" },
};

// The drawing, its lines tinted in the look's accent colour, on a soft round wash of the same colour.
const Art = ({ image, accent, night }) => (
  <div style={{ position: "relative", width: 480, height: 380, margin: "24px 0", alignSelf: "center" }}>
    <div style={{ position: "absolute", left: 60, top: 10, width: 360, height: 360, borderRadius: "50%",
      background: accent, opacity: 0.14 }} />
    <div style={{ position: "absolute", inset: 0, isolation: "isolate", background: night ? "#000" : "#fff", mixBlendMode: night ? "screen" : "multiply" }}>
      <Img src={image} style={{ width: "100%", height: "100%", objectFit: "contain",
        filter: night ? "grayscale(1) invert(1) contrast(1.2)" : "grayscale(1) contrast(1.2)" }} />
      <div style={{ position: "absolute", inset: 0, background: accent, mixBlendMode: night ? "multiply" : "screen" }} />
    </div>
  </div>
);

// A real photo or clip, in full colour, in a rounded frame; the credit (who made it, its licence) under it.
const Photo = ({ image, clip, credit, soft, night }) => {
  const fill = { width: "100%", height: "100%", objectFit: "cover", display: "block" };
  return (
    <div style={{ width: 860, margin: "34px 0", alignSelf: "center" }}>
      <div style={{ width: 860, height: 480, borderRadius: 26, overflow: "hidden", background: night ? "#000" : "#ddd",
        boxShadow: night ? "0 18px 40px rgba(0,0,0,0.55)" : "0 18px 36px rgba(60,40,20,0.20)" }}>
        {clip ? <OffthreadVideo src={staticFile(clip)} muted style={fill} /> : <Img src={image} style={fill} />}
      </div>
      {credit ? <div style={{ fontFamily: sans, fontSize: 19, lineHeight: 1.3, color: soft, marginTop: 12,
        textAlign: "right", whiteSpace: "nowrap", overflow: "hidden", textOverflow: "ellipsis" }}>{credit}</div> : null}
    </div>
  );
};

const HEX = /^#[0-9a-f]{6}$/i;
const usable = (t) => !!t && ["paper", "ink", "soft", "accent"].every((k) => HEX.test(t[k] || ""));

export const Slide = ({ look, theme = null, kind, label, heading, text, image, cover, number, total, handle,
  brand = "SOULNITY", media = "", credit = "", clip = "" }) => {
  const fromCover = usable(theme);
  const { paper, ink, soft, accent } = fromCover ? theme : (LOOKS[look] || LOOKS.classic);
  const face = fromCover && theme.font === "sans" ? sans : book;
  const centre = kind !== "point";
  const night = fromCover ? !!theme.dark : look === "night";
  const real = kind === "point" && (clip || (image && media === "photo"));
  const picture = real ? <Photo image={image} clip={clip} credit={credit} soft={soft} night={night} />
    : image ? <Art image={image} accent={accent} night={night} /> : null;
  return (
    <AbsoluteFill style={{ background: paper, color: ink, fontFamily: face, padding: real ? "150px 110px" : "190px 120px",
      justifyContent: "center", textAlign: centre ? "center" : "left" }}>
      {brand ? <div style={{ position: "absolute", top: 80, left: 90, display: "flex", gap: 18, alignItems: "center",
        fontFamily: sans, fontSize: 26, letterSpacing: 6, color: soft }}>
        <span style={{ display: "inline-block", width: 30, height: 30, borderTop: `5px solid ${ink}`,
          borderBottom: `5px solid ${ink}`, transform: "skewY(-30deg)" }} />{brand}
      </div> : null}
      {number % 2 === 0 ? picture : null}
      {kind === "cover" && cover ? <div style={{ display: "flex", justifyContent: "center", marginBottom: 64 }}>
        <Img src={cover} style={{ height: 330, maxWidth: 250, objectFit: "cover", borderRadius: 8,
          boxShadow: night ? "0 18px 40px rgba(0,0,0,0.55)" : "0 18px 36px rgba(60,40,20,0.22)",
          outline: `1px solid ${soft}33` }} /></div> : null}
      {label ? <div style={{ fontFamily: sans, fontSize: 28, fontWeight: 700, letterSpacing: 6, marginBottom: 36, color: accent }}>
        {label}</div> : null}
      <div style={{ fontSize: kind === "cover" ? (cover ? 84 : 100) : real ? 62 : 72, lineHeight: 1.14,
        textTransform: kind === "cover" ? "uppercase" : "none" }}>{heading}</div>
      <div style={{ fontSize: centre ? 40 : real ? 38 : 44, lineHeight: 1.42, marginTop: real ? 28 : 40 }}>{text}</div>
      {number % 2 === 1 && kind === "point" ? picture : null}
      <div style={{ position: "absolute", bottom: 70, left: 0, right: 0, textAlign: "center", fontFamily: sans,
        fontSize: 24, letterSpacing: 6, color: soft }}>{(handle || "").toUpperCase()}</div>
    </AbsoluteFill>
  );
};

const hand = "'Segoe Print', 'Comic Sans MS', cursive";
const INK = "#2b211b", RUST = "#b7481b", TAPE = "#e2a25a";

const Box = ({ title, style, children }) => (
  <div style={{ position: "absolute", border: "3px dashed #6d5c4c", borderRadius: 26, padding: "42px 28px 18px",
    ...style }}>
    <div style={{ position: "absolute", top: -26, left: "50%", transform: "translateX(-50%) rotate(-1deg)",
      background: TAPE, padding: "4px 26px", fontSize: 25, fontWeight: 700, whiteSpace: "nowrap" }}>{title}</div>
    {children}
  </div>
);
const Note = ({ style, children }) => (
  <div style={{ position: "absolute", background: "#ecdcbc", padding: "26px 28px",
    boxShadow: "0 8px 20px rgba(60,40,20,0.22)", ...style }}>{children}</div>
);
const Doodles = () => (
  <svg width="1080" height="1350" style={{ position: "absolute" }} fill="none" stroke="#4a3b2e" strokeWidth="3"
    strokeLinecap="round" strokeLinejoin="round">
    <circle cx="90" cy="80" r="30" fill="#e8b25c" />
    {[0, 45, 90, 135, 180, 225, 270, 315].map((a) => <path key={a} d="M90 30v-16"
      transform={`rotate(${a} 90 80)`} />)}
    <path d="M860 150l80-110 34 46 30-30 60 94zM922 66l20 22 12-16 14 14" />
    <path d="M250 80q8-30 40-22 16-26 46-6 34-4 30 28z" />
    {[[500, 1310], [60, 1300], [1030, 1300], [300, 330]].map(([x, y]) =>
      <path key={x + "-" + y} d={`M${x} ${y - 14}l4 10 10 4-10 4-4 10-4-10-10-4 10-4z`} />)}
    <path d="M990 1230q40-60 10-120m0 40l-26-16m30 46l28-20m-34 52l-28-14" />
  </svg>
);

export const Review = ({ title, author, cover, tagline, idea, moods, themes, review, tryThis, rating, handle }) => (
  <AbsoluteFill style={{ background: "radial-gradient(circle at 40% 30%, #f7ecd6, #ecdbbb)", color: INK,
    fontFamily: hand }}>
    <Doodles />
    <div style={{ position: "absolute", top: 36, left: 250, width: 580, textAlign: "center" }}>
      <div style={{ fontFamily: "'Segoe Script', " + hand, color: RUST, lineHeight: 1.15, fontWeight: 700,
        fontSize: title.length > 24 ? 56 : title.length > 14 ? 72 : 92 }}>{title}</div>
      <div style={{ fontSize: 32, marginTop: 6 }}>by {author.toUpperCase()}</div>
    </div>
    <Note style={{ left: 36, top: 160, width: 220, fontSize: 23, lineHeight: 1.45, transform: "rotate(-3deg)" }}>
      {idea}</Note>
    <div style={{ position: "absolute", left: 850, top: 190, width: 200, fontSize: 26, lineHeight: 1.45,
      textAlign: "center" }}>{tagline}</div>

    <div style={{ position: "absolute", left: 70, top: 390, width: 460, height: 700, display: "flex",
      alignItems: "center", justifyContent: "center" }}>
      {cover ? <Img src={cover} style={{ maxWidth: 460, maxHeight: 700, minWidth: 380, objectFit: "cover",
        borderRadius: 8, transform: "rotate(-2.5deg)", boxShadow: "0 24px 46px rgba(50,30,10,0.38)" }} />
        : <div style={{ width: 430, height: 650, background: "linear-gradient(#d9631f, #8d2d14)", color: "#fbeedb",
          borderRadius: 8, transform: "rotate(-2.5deg)", display: "flex", flexDirection: "column", textAlign: "center",
          justifyContent: "center", padding: 34, boxShadow: "0 24px 46px rgba(50,30,10,0.38)" }}>
          <div style={{ fontFamily: book, fontSize: 62, textTransform: "uppercase", lineHeight: 1.1 }}>{title}</div>
          <div style={{ marginTop: 40, fontSize: 30 }}>{author}</div></div>}
    </div>

    <Box title={rating ? "READERS' RATING" : "MOOD"} style={{ left: 580, top: 330, width: 440, height: rating ? 150 : 240,
      fontSize: 24, lineHeight: 1.5 }}>
      {rating ? <div style={{ textAlign: "center", fontSize: 30 }}>
        <span style={{ color: "#c8701c", fontSize: 40 }}>{"\u2605".repeat(Math.round(parseFloat(rating)))}</span>
        {"  "}{rating}/5<div style={{ fontSize: 17 }}>Open Library</div></div>
        : moods.map((m) => <div key={m}>• {m.toUpperCase()}</div>)}
    </Box>
    {rating ? <Box title="MOOD" style={{ left: 580, top: 515, width: 440, height: 215, fontSize: 24, lineHeight: 1.5 }}>
      {moods.map((m) => <div key={m}>• {m.toUpperCase()}</div>)}</Box> : null}
    <Box title="MINI REVIEW" style={{ left: 580, top: rating ? 770 : 620, width: 440, height: rating ? 500 : 640,
      fontSize: review.length > 260 ? 25 : rating ? 27 : 31, lineHeight: 1.6 }}>{review}</Box>

    <Note style={{ left: 40, top: 1110, width: 280, fontSize: 22, lineHeight: 1.45, padding: "34px 24px 16px" }}>
      <div style={{ position: "absolute", top: -22, left: 40, background: TAPE, padding: "2px 24px",
        fontWeight: 700 }}>THEMES</div>
      {themes.slice(0, 5).map((t) => <div key={t}>♡ {t}</div>)}
    </Note>
    <Note style={{ left: 350, top: 1130, width: 160, fontSize: 20, lineHeight: 1.45, borderRadius: 40,
      textAlign: "center", padding: "20px 18px" }}>
      <b>Try this</b><br />{tryThis}</Note>
    <div style={{ position: "absolute", bottom: 14, right: 40, fontSize: 22, color: "#6d5c4c" }}>{handle}</div>
  </AbsoluteFill>
);
