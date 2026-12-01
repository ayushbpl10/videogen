/**
 * Batch Kokoro TTS worker for videogen long-form (loads the model once for many lines).
 * Copied into the OpenReels tree at runtime so `kokoro-js` resolves from its node_modules.
 * Input:  JSON file at argv[2] -> { voice, outDir, items: [{ id, text }] }
 * Output: <outDir>/<id>.wav (32-bit float mono, 24 kHz) per item.
 */
import { readFileSync, writeFileSync } from "node:fs";
import { join } from "node:path";

interface Cfg { voice: string; outDir: string; items: { id: string; text: string }[] }

function wavHeader(dataSize: number, sampleRate: number, channels: number, bitDepth: number, fmt: number): Buffer {
  const h = Buffer.alloc(44);
  h.write("RIFF", 0); h.writeUInt32LE(36 + dataSize, 4); h.write("WAVE", 8); h.write("fmt ", 12);
  h.writeUInt32LE(16, 16); h.writeUInt16LE(fmt, 20); h.writeUInt16LE(channels, 22);
  h.writeUInt32LE(sampleRate, 24); h.writeUInt32LE(sampleRate * channels * (bitDepth / 8), 28);
  h.writeUInt16LE(channels * (bitDepth / 8), 32); h.writeUInt16LE(bitDepth, 34);
  h.write("data", 36); h.writeUInt32LE(dataSize, 40);
  return h;
}

function parseWav(buf: Buffer) {
  let off = 12, fmt = 1, ch = 1, sr = 24000, bits = 16, pcm = Buffer.alloc(0);
  while (off < buf.length - 8) {
    const id = buf.toString("ascii", off, off + 4), size = buf.readUInt32LE(off + 4);
    if (id === "fmt ") { fmt = buf.readUInt16LE(off + 8); ch = buf.readUInt16LE(off + 10); sr = buf.readUInt32LE(off + 12); bits = buf.readUInt16LE(off + 22); }
    if (id === "data") { pcm = buf.subarray(off + 8, off + 8 + size); break; }
    off += 8 + size;
  }
  return { fmt, ch, sr, bits, pcm };
}

async function main() {
  const cfg: Cfg = JSON.parse(readFileSync(process.argv[2]!, "utf-8"));
  const { KokoroTTS, TextSplitterStream } = await import("kokoro-js");
  const tts = await KokoroTTS.from_pretrained("onnx-community/Kokoro-82M-v1.0-ONNX", { dtype: "q8" });
  for (const [i, item] of cfg.items.entries()) {
    const splitter = new TextSplitterStream();
    const stream = tts.stream(splitter, { voice: cfg.voice as "af_heart" });
    splitter.push(item.text);
    splitter.close();
    const parts: Buffer[] = [];
    let meta = { fmt: 3, ch: 1, sr: 24000, bits: 32 };
    for await (const { audio } of stream) {
      const w = parseWav(Buffer.from(audio.toWav()));
      meta = { fmt: w.fmt, ch: w.ch, sr: w.sr, bits: w.bits };
      parts.push(w.pcm);
    }
    if (!parts.length) throw new Error(`Kokoro produced no audio for item ${item.id}`);
    const pcm = Buffer.concat(parts);
    writeFileSync(join(cfg.outDir, `${item.id}.wav`), Buffer.concat([wavHeader(pcm.length, meta.sr, meta.ch, meta.bits, meta.fmt), pcm]));
    if ((i + 1) % 10 === 0) console.log(`tts ${i + 1}/${cfg.items.length}`);
  }
}

main().catch((e) => { console.error(e instanceof Error ? e.message : String(e)); process.exit(1); });
