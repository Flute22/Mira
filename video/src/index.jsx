// The caption, label and proof card designs. Each is a still picture; mira/framing.py lays them over the video.
import React from "react";
import { AbsoluteFill, Composition, registerRoot } from "remotion";
import { Motion } from "./motion";
import { Cinema } from "./cinema";
import { Faceless } from "./faceless";
import { Slide, Review, CLIP_SECONDS } from "./carousel";

const heavy = "'Segoe UI Black', 'Segoe UI', Arial, sans-serif";
const serif = "Georgia, 'Times New Roman', serif";

// Black style: two lines, said words white, the word being said in colour, the next words grey.
const Caption = ({ text, now, colour }) => (
  <AbsoluteFill style={{ alignItems: "center" }}>
    <div style={{ marginTop: 20, width: 900, textAlign: "center", fontFamily: heavy, fontWeight: 900, fontSize: 66,
      lineHeight: 1.12, textTransform: "uppercase", letterSpacing: 0.5,
      textShadow: "0 4px 18px rgba(0,0,0,0.9), 0 0 3px rgba(0,0,0,0.9)" }}>
      {text.split(/\s+/).map((w, i) => (
        <span key={i} style={{ color: i === now ? colour : i < now ? "white" : "rgba(255,255,255,0.45)" }}>
          {w}{" "}
        </span>
      ))}
    </div>
  </AbsoluteFill>
);

// Visual style: the spoken word in a small dark label.
const Label = ({ text }) => (
  <AbsoluteFill style={{ alignItems: "center", justifyContent: "center" }}>
    <div style={{ background: "rgba(34,34,34,0.92)", color: "white", fontFamily: "'Segoe UI', Arial, sans-serif",
      fontWeight: 600, fontSize: 40, padding: "8px 18px", borderRadius: 10, letterSpacing: 0.5 }}>{text}</div>
  </AbsoluteFill>
);

// Visual style: where a fact was reported, and how sure Mira's fact check was.
const Proof = ({ publisher, date, title, stamp }) => (
  <AbsoluteFill style={{ alignItems: "center", justifyContent: "flex-end", fontFamily: "'Segoe UI', Arial, sans-serif" }}>
    <div style={{ width: 960, background: "#f4f0e7", borderRadius: 30, padding: "30px 46px 34px", color: "#191816",
      boxShadow: "0 14px 40px rgba(0,0,0,0.35)" }}>
      <div style={{ fontSize: 32, color: "#69645a" }}>{[publisher, date].filter(Boolean).join("  •  ")}</div>
      <div style={{ fontFamily: heavy, fontSize: title.length > 90 ? 42 : 52, lineHeight: 1.18, margin: "10px 0 18px",
        display: "-webkit-box", WebkitBoxOrient: "vertical", WebkitLineClamp: 3, overflow: "hidden" }}>{title}</div>
      <span style={{ background: stamp === "VERIFIED" ? "#2e8b57" : "#c47a14", color: "white", fontWeight: 700,
        fontSize: 30, padding: "6px 18px", borderRadius: 10 }}>{stamp}</span>
    </div>
  </AbsoluteFill>
);

const base = { width: 1080, fps: 30, durationInFrames: 1 };

registerRoot(() => (
  <>
    <Composition id="Motion" component={Motion} {...base} height={1920}
      calculateMetadata={({ props }) => ({ durationInFrames: props.frames })}
      defaultProps={{ video: "", x: 50, frames: 1, scenes: [], words: [] }} />
    <Composition id="Cinema" component={Cinema} {...base} height={1920}
      calculateMetadata={({ props }) => ({ durationInFrames: props.frames })}
      defaultProps={{ video: "", frames: 1, scenes: [], captions: [] }} />
    <Composition id="Faceless" component={Faceless} {...base} height={1920}
      calculateMetadata={({ props }) => ({ durationInFrames: props.frames })}
      defaultProps={{ audio: "", frames: 1, scenes: [], captions: [], overlap: 12 }} />
    <Composition id="Slide" component={Slide} {...base} height={1350}
      defaultProps={{ look: "classic", kind: "cover", label: "", heading: "", text: "", image: "", number: 1, total: 1, handle: "" }} />
    <Composition id="SlideClip" component={Slide} {...base} height={1350} durationInFrames={CLIP_SECONDS * base.fps}
      defaultProps={{ look: "classic", kind: "point", label: "", heading: "", text: "", image: "", number: 2, total: 2,
        handle: "", media: "photo", credit: "", clip: "" }} />
    <Composition id="Review" component={Review} {...base} height={1350}
      defaultProps={{ title: "", author: "", cover: "", tagline: "", idea: "", moods: [], themes: [], review: "",
        tryThis: "", rating: "", handle: "" }} />
    <Composition id="Caption" component={Caption} {...base} height={300}
      defaultProps={{ text: "", now: 0, colour: "#ffe14d" }} />
    <Composition id="Label" component={Label} {...base} height={140} defaultProps={{ text: "" }} />
    <Composition id="Proof" component={Proof} {...base} height={460}
      defaultProps={{ publisher: "", date: "", title: "", stamp: "VERIFIED" }} />
  </>
));
