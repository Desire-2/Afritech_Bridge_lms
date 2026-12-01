/**
 * Regression tests for the live video-watch gate.
 *
 * Run with: npm run test:rules
 * (node's built-in test runner via tsx — no extra test framework needed)
 */
import { describe, it } from "node:test";
import assert from "node:assert/strict";
import { videoWatchGate } from "../learningRules";

const duplicateEmbeds = JSON.stringify([
  { type: "text", content: "intro" },
  { type: "video", url: "https://www.youtube.com/watch?v=abc123" },
  { type: "text", content: "recap" },
  { type: "video", url: "https://youtu.be/abc123" },
]);

const distinctVideos = JSON.stringify([
  { type: "video", url: "https://www.youtube.com/watch?v=aaa" },
  { type: "text", content: "middle" },
  { type: "video", url: "https://www.youtube.com/watch?v=bbb" },
]);

describe("videoWatchGate", () => {
  it("shares coverage between duplicate embeds of one video", () => {
    const gate = videoWatchGate({
      contentType: "mixed",
      contentData: duplicateEmbeds,
      videoProgress: 0,
      videoCompleted: false,
      mixedVideoProgress: { 1: 96, 3: 12 },
    });

    assert.equal(gate.hasVideoContent, true);
    assert.equal(gate.hasUnwatchedVideo, false);
  });

  it("still blocks when the shared video is below the threshold", () => {
    const gate = videoWatchGate({
      contentType: "mixed",
      contentData: duplicateEmbeds,
      videoProgress: 0,
      videoCompleted: false,
      mixedVideoProgress: { 1: 40, 3: 40 },
    });

    assert.equal(gate.hasUnwatchedVideo, true);
  });

  it("requires every distinct video to be watched", () => {
    const partiallyWatched = videoWatchGate({
      contentType: "mixed",
      contentData: distinctVideos,
      videoProgress: 0,
      videoCompleted: false,
      mixedVideoProgress: { 0: 100, 2: 20 },
    });
    assert.equal(partiallyWatched.hasUnwatchedVideo, true);

    const fullyWatched = videoWatchGate({
      contentType: "mixed",
      contentData: distinctVideos,
      videoProgress: 0,
      videoCompleted: false,
      mixedVideoProgress: { 0: 100, 2: 95 },
    });
    assert.equal(fullyWatched.hasUnwatchedVideo, false);
  });

  it("gates videos embedded in markdown text lessons", () => {
    const gate = videoWatchGate({
      contentType: "text",
      contentData: [
        "## Watch first",
        "",
        "https://www.youtube.com/watch?v=dQw4w9WgXcQ",
        "",
        "## Wrap up",
        "",
        "Done.",
      ].join("\n"),
      videoProgress: 0,
      videoCompleted: false,
      mixedVideoProgress: {},
    });

    assert.equal(gate.hasVideoContent, true);
    assert.equal(gate.hasUnwatchedVideo, true);
  });

  it("does not gate text lessons without video", () => {
    const gate = videoWatchGate({
      contentType: "text",
      contentData: "## Notes\n\nJust reading here.",
      videoProgress: 0,
      videoCompleted: false,
      mixedVideoProgress: {},
    });

    assert.equal(gate.hasVideoContent, false);
    assert.equal(gate.hasUnwatchedVideo, false);
  });
});
