/**
 * Phase 1 export: build the versioned data snapshot from source data.
 *
 * Sources (fetched at export time only; the bot never touches the network):
 *   - zwift-data (npm package, pinned in package.json) — routes, segments,
 *     streams, bike identity data.
 *   - andipaetzold/zwiftmap worldConfigs (raw GitHub, pinned commit) —
 *     surface polygons.
 *   - zwiftinsider.com /crr, /frames, /wheels — performance layer.
 *
 * Outputs (data/):
 *   - zwift-data.json          raw catalog + streams
 *   - surfaces.json            surface polygons per world, file order
 *   - bikes.json               zwift-data bikes joined to ZwiftInsider
 *   - routes-preprocessed.json simulation-ready segments (surface +
 *                              gradient computed once, here)
 *   - coverage-report.json     counts and per-route surface coverage
 *   - manifest.json            source versions/dates/counts (only file
 *                              allowed to differ between runs: timestamps)
 *
 * Deterministic apart from manifest timestamps. Fails loudly on any
 * source or invariant error — a bad snapshot must stop the pipeline.
 */
import { mkdir, writeFile } from "node:fs/promises";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import {
  bikeFrames,
  bikeFrontWheels,
  bikeRearWheels,
  routes,
  segments,
  worlds,
} from "zwift-data";
import { routes as routeStreams, segments as segmentStreams } from "zwift-data/streams";
import zwiftDataPkg from "zwift-data/package.json" with { type: "json" };

const ROOT = join(dirname(fileURLToPath(import.meta.url)), "..");
const DATA_DIR = join(ROOT, "data");

/** Pinned ZwiftMap commit (Phase 0 audit). Bump deliberately, then re-run Phase 0 checks. */
const ZWIFTMAP_COMMIT = "b6e2f689c0681d9bcad57c7a58a33e13f3f74473";
const ZWIFTMAP_RAW = `https://raw.githubusercontent.com/andipaetzold/zwiftmap/${ZWIFTMAP_COMMIT}/frontend/src/constants/worldConfigs`;

/** worldConfig file name -> zwift-data world slug */
const WORLD_FILES: Record<string, string> = {
  bologna: "bologna",
  critCity: "crit-city",
  france: "france",
  innsbruck: "innsbruck",
  london: "london",
  "makuri-islands": "makuri-islands",
  newYork: "new-york",
  paris: "paris",
  richmond: "richmond",
  scotland: "scotland",
  watopia: "watopia",
  yorkshire: "yorkshire",
};

const ZI = {
  crr: "https://zwiftinsider.com/crr",
  frames: "https://zwiftinsider.com/frames",
  wheels: "https://zwiftinsider.com/wheels",
};

/** ZwiftInsider surface name -> ZwiftMap surface name (Phase 0 decision). */
const CRR_SURFACE_MAP: Record<string, string> = {
  Pavement: "Tarmac",
  "Ice/Snow": "Snow",
};

type LatLng = [number, number];
type SurfacePolygon = { type: string; polygon: LatLng[] };
type Stream = { latlng: LatLng[]; distance: number[]; altitude: number[] };

type PreprocessedSegment = {
  distance_m: number;
  gradient: number;
  surface: string;
  elevation_start_m: number;
  elevation_end_m: number;
};

type PreprocessedEntry = {
  kind: "route" | "segment";
  world: string;
  distance_m: number | null;
  metadata_distance_km: number | null;
  lead_in_included: boolean;
  segments: PreprocessedSegment[] | null;
  fallback: "no_stream" | null;
};

type ZiPerformanceRow = { label: string; flat_s_per_hour: number; climb_s_per_hour: number };

type ZiDetail = {
  zimetrics: { aero: number | null; climb: number | null; aero_tt: number | null; climb_tt: number | null };
  /** Frames: rows "Stage 0".."Stage 5". Wheels: rows "Road" and "TT".
   *  Seconds saved per hour vs the stage-0 baseline (Zwift Carbon for
   *  road frames, Zwift TT for TT frames, 32mm Carbon wheelset for
   *  wheels), 75 kg / 183 cm / 300 W on tarmac. */
  performance: ZiPerformanceRow[] | null;
  performance_error: string | null;
};

type ZiRow = {
  make: string;
  model: string;
  price: number | null;
  level: number | null;
  aero: number | null;
  weight: number | null;
  type: string;
  retired: boolean;
  url: string | null;
  /** Enriched from the detail page (Phase 3 calibration input). */
  detail: ZiDetail | null;
};

type ZiFrame = {
  id: number;
  name: string;
  modelYear: number | null;
  isTT: boolean;
  zi: ZiRow | null;
  zi_matched: boolean;
};

type Wheelset = {
  key: string;
  front: { id: number; name: string; imageName: string };
  rear: { id: number; name: string; imageName: string };
  zi: ZiRow | null;
  zi_matched: boolean;
  join_ambiguous: boolean;
};

type UnpairedWheel = {
  side: "front" | "rear";
  id: number;
  name: string;
  imageName: string;
  reason: string;
};

async function fetchText(url: string): Promise<string> {
  const res = await fetch(url, { headers: { "User-Agent": "zwift-discord-bot-export/1.0" } });
  if (!res.ok) throw new Error(`Fetch failed ${res.status} ${res.statusText}: ${url}`);
  return res.text();
}

function writeJson(name: string, data: unknown): void {
  return writeFile(join(DATA_DIR, name), JSON.stringify(data, null, 2) + "\n", "utf8").then(() => undefined);
}

function decodeEntities(s: string): string {
  return s
    .replace(/&amp;/g, "&")
    .replace(/&lt;/g, "<")
    .replace(/&gt;/g, ">")
    .replace(/&quot;/g, '"')
    .replace(/&#39;|&apos;/g, "'")
    .replace(/&nbsp;/g, " ");
}

function stripTags(html: string): string {
  return decodeEntities(html.replace(/<[^>]*>/g, " ")).replace(/\s+/g, " ").trim();
}

/** Parse all <table> blocks into rows of cell text (raw cell HTML kept for retired detection). */
function parseTables(html: string): { cells: string[]; rawCells: string[] }[][] {
  const tables: { cells: string[]; rawCells: string[] }[][] = [];
  for (const tableMatch of html.matchAll(/<table\b[^>]*>([\s\S]*?)<\/table>/gi)) {
    const rows: { cells: string[]; rawCells: string[] }[] = [];
    for (const rowMatch of tableMatch[1].matchAll(/<tr\b[^>]*>([\s\S]*?)<\/tr>/gi)) {
      const rawCells = [...rowMatch[1].matchAll(/<t[dh]\b[^>]*>([\s\S]*?)<\/t[dh]>/gi)].map((m) => m[1]);
      if (rawCells.length > 0) rows.push({ cells: rawCells.map(stripTags), rawCells });
    }
    if (rows.length > 0) tables.push(rows);
  }
  return tables;
}

function parseNumber(text: string): number | null {
  const cleaned = text.replace(/,/g, "").trim();
  if (cleaned === "" || cleaned === "-") return null;
  const n = Number(cleaned);
  return Number.isFinite(n) ? n : null;
}

function parseZiLastUpdated(html: string): string | null {
  const matches = [...html.matchAll(/class="[^"]*\bupdated\b[^"]*"[^>]*datetime="([^"]+)"/g)];
  return matches.length > 0 ? matches[matches.length - 1][1] : null;
}

function parseZiRows(html: string, url: string): { rows: ZiRow[]; lastUpdated: string | null } {
  const tables = parseTables(html);
  if (tables.length === 0) throw new Error(`No tables found on ${url}`);
  const table = tables[0];
  const header = table[0].cells.map((c) => c.toLowerCase());
  const idx = (name: string) => header.indexOf(name);
  const iMake = idx("make"), iModel = idx("model"), iPrice = idx("price"),
    iLevel = idx("level req"), iAero = idx("aero"), iWeight = idx("weight"), iType = idx("type");
  if ([iMake, iModel, iPrice, iLevel, iAero, iWeight, iType].some((i) => i < 0)) {
    throw new Error(`Unexpected table header on ${url}: ${header.join(", ")}`);
  }
  const rows: ZiRow[] = [];
  for (const row of table.slice(1)) {
    const link = row.rawCells[iModel].match(/<a\b[^>]*href="([^"]+)"/i);
    rows.push({
      make: row.cells[iMake],
      model: row.cells[iModel],
      price: parseNumber(row.cells[iPrice]),
      level: parseNumber(row.cells[iLevel]),
      aero: parseNumber(row.cells[iAero]),
      weight: parseNumber(row.cells[iWeight]),
      type: row.cells[iType],
      retired: /<s\b/i.test(row.rawCells[iPrice]),
      url: link ? link[1] : null,
      detail: null,
    });
  }
  return { rows, lastUpdated: parseZiLastUpdated(html) };
}

/** Parse ZIMetrics ratings and the embedded Google-Charts performance
 *  data (URL-encoded arrayToDataTable) from a frame/wheel detail page. */
function parseZiDetail(html: string): ZiDetail {
  const zimetrics: ZiDetail["zimetrics"] = { aero: null, climb: null, aero_tt: null, climb_tt: null };
  for (const m of html.matchAll(/(Aero Rating|Climb Rating)(?: \(TT\))?:(?:<\/strong>)?\s*([\d.]+)\/100/g)) {
    const base = m[1] === "Aero Rating" ? "aero" : "climb";
    const key = `${base}${m[0].includes("(TT)") ? "_tt" : ""}` as keyof ZiDetail["zimetrics"];
    zimetrics[key] = Number(m[2]);
  }
  let performance: ZiPerformanceRow[] | null = null;
  let performance_error: string | null = null;
  const chart = html.match(/arrayToDataTable%28(.+?)%5D%29/);
  if (!chart) {
    performance_error = "no performance chart found";
  } else {
    const decoded = decodeURIComponent(chart[1]);
    const rows = [...decoded.matchAll(/\['([^']+)',\s*(-?[\d.]+),\s*(-?[\d.]+)\]/g)]
      .filter((m) => m[1] !== "Stage")
      .map((m) => ({ label: m[1], flat_s_per_hour: Number(m[2]), climb_s_per_hour: Number(m[3]) }));
    if (rows.length === 0) performance_error = "performance chart had no data rows";
    else performance = rows;
  }
  return { zimetrics, performance, performance_error };
}

async function fetchTextRetry(url: string): Promise<string> {
  try {
    return await fetchText(url);
  } catch {
    await new Promise((r) => setTimeout(r, 500));
    return fetchText(url);
  }
}

/** Enrich matched ZwiftInsider rows with detail-page data (batched).
 *  A failed page is recorded, not fatal: calibration flags such bikes
 *  as uncalibrated instead of ranking them on invented numbers. */
async function enrichZiDetails(rows: ZiRow[]): Promise<string[]> {
  const byUrl = new Map<string, ZiRow[]>();
  for (const row of rows) {
    if (row.url) {
      const list = byUrl.get(row.url) ?? [];
      list.push(row);
      byUrl.set(row.url, list);
    }
  }
  const failures: string[] = [];
  const urls = [...byUrl.keys()].sort();
  for (let i = 0; i < urls.length; i += 8) {
    await Promise.all(
      urls.slice(i, i + 8).map(async (url) => {
        try {
          const detail = parseZiDetail(await fetchTextRetry(url));
          for (const row of byUrl.get(url)!) row.detail = detail;
        } catch (err) {
          failures.push(url);
          const detail: ZiDetail = {
            zimetrics: { aero: null, climb: null, aero_tt: null, climb_tt: null },
            performance: null,
            performance_error: err instanceof Error ? err.message : String(err),
          };
          for (const row of byUrl.get(url)!) row.detail = detail;
        }
      }),
    );
  }
  return failures;
}

async function fetchWorldConfigs(): Promise<Record<string, SurfacePolygon[]>> {
  const result: Record<string, SurfacePolygon[]> = {};
  for (const [file, slug] of Object.entries(WORLD_FILES)) {
    const text = await fetchText(`${ZWIFTMAP_RAW}/${file}.ts`);
    const polygons: SurfacePolygon[] = [];
    for (const m of text.matchAll(
      /type:\s*SurfaceType\.(\w+),\s*polygon:\s*\[([\s\S]*?)\]\s*,?\s*\n\s*\}/g,
    )) {
      const coords: LatLng[] = [...m[2].matchAll(/\[(-?[\d.]+),\s*(-?[\d.]+)\]/g)].map(
        (c) => [Number(c[1]), Number(c[2])] as LatLng,
      );
      if (coords.length < 3) throw new Error(`Polygon with <3 points in ${file}.ts`);
      polygons.push({ type: m[1], polygon: coords });
    }
    result[slug] = polygons;
  }
  return result;
}

/** Normalize a bike name for joining: lowercase, alphanumeric only. */
function normName(s: string): string {
  return s.toLowerCase().replace(/[^a-z0-9]/g, "");
}

/**
 * Normalize a wheel name for joining: strip leading brand token(s)
 * (repeated brands like "Zwift Zwift …", "Cadex CADEX …", flexible
 * spacing like "DT Swiss" / "Black Inc"), strip a leading "DURA-ACE",
 * and strip a trailing "Front Wheel" / "Rear Wheel" / "Wheels".
 */
/** Strip brand / DURA-ACE / trailing wheel suffix from a wheel name. */
function stripWheelAffixes(s: string): string {
  let t = s;
  const brand = /^(Zwift|Zipp|DT\s*Swiss|Black\s*Inc|Reserve|Cadex|Novatec|Lightweight|Swiss\s*Side|Princeton(?:\s+CarbonWorks)?|Enve|Roval|Shimano|Mavic|Campagnolo|Bontrager|HED|Giant|Miche|FFWD)\s+/i;
  while (brand.test(t)) t = t.replace(brand, "");
  t = t.replace(/^DURA-ACE\s+/i, "");
  t = t.replace(/\s+(front\s+|rear\s+)?wheels?$/i, "");
  return t;
}

function normWheelName(s: string): string {
  return normName(stripWheelAffixes(s));
}

function isYearSuffixedImageName(imageName: string): boolean {
  return /20\d\d$/.test(imageName);
}

function joinFrames(ziRows: ZiRow[]): { frames: ZiFrame[]; unmatchedZi: ZiRow[] } {
  const usedZi = new Set<ZiRow>();
  const usedFrames = new Set<number>();
  const result = new Map<number, ZiRow | null>();

  // Pass 1: ZI model with trailing year -> frame with that modelYear.
  for (const zi of ziRows) {
    const yearMatch = zi.model.match(/^(.*?)\s+(20\d\d)$/);
    if (!yearMatch) continue;
    const frame = bikeFrames.find(
      (f) => !usedFrames.has(f.id) && f.modelYear === Number(yearMatch[2]) &&
        normName(f.name) === normName(`${zi.make} ${yearMatch[1]}`),
    );
    if (frame) {
      result.set(frame.id, zi);
      usedZi.add(zi);
      usedFrames.add(frame.id);
    }
  }
  // Pass 2: normalized full name among leftovers.
  for (const zi of ziRows) {
    if (usedZi.has(zi)) continue;
    const frame = bikeFrames.find(
      (f) => !usedFrames.has(f.id) && normName(f.name) === normName(`${zi.make} ${zi.model}`),
    );
    if (frame) {
      result.set(frame.id, zi);
      usedZi.add(zi);
      usedFrames.add(frame.id);
    }
  }
  // Pass 3: token-subset among leftovers. Handles year off-by-one
  // (Allied Able 2022 vs 2021), double brands (Brompton Brompton P Line),
  // inserted tokens (Dogma F8, TCR Advanced …, Roo V-PR), year-suffixed
  // zwift-data names (Aeroad 2015, Noah Fast 2019), and Z1 <-> 1
  // (Concept 1 (Tron) vs Concept Z1). Make must match as a prefix;
  // year tokens are ignored; parentheticals are dropped.
  const tokenize = (s: string): string[] =>
    s
      .replace(/\([^)]*\)/g, " ")
      .split(/[^a-z0-9]+/i)
      .map((t) => t.toLowerCase().replace(/^z1$/, "1"))
      .filter((t) => t !== "" && !/^20\d\d$/.test(t))
      .filter((t, i, arr) => i === 0 || t !== arr[i - 1]);
  const restTokens = (tokens: string[], makeKey: string): string[] => {
    // Drop leading tokens whose concatenation equals the make key
    // (handles "QuintanaRoo" as one token vs make "Quintana Roo").
    let acc = "";
    let i = 0;
    while (i < tokens.length && acc.length < makeKey.length) {
      acc += tokens[i];
      i++;
    }
    return acc === makeKey ? tokens.slice(i) : tokens;
  };
  for (const zi of ziRows) {
    if (usedZi.has(zi)) continue;
    const makeKey = normName(zi.make);
    const ziRest = restTokens(tokenize(`${zi.make} ${zi.model}`), makeKey);
    const candidates = bikeFrames
      .filter((f) => !usedFrames.has(f.id) && normName(f.name).startsWith(makeKey))
      .map((f) => ({ frame: f, rest: restTokens(tokenize(f.name), makeKey) }))
      .filter(({ rest }) =>
        ziRest.every((t) => rest.includes(t)) || rest.every((t) => ziRest.includes(t)),
      )
      .sort((a, b) => {
        const symDiff = (x: string[], y: string[]) =>
          x.filter((t) => !y.includes(t)).length + y.filter((t) => !x.includes(t)).length;
        return (
          symDiff(a.rest, ziRest) - symDiff(b.rest, ziRest) ||
          (a.frame.modelYear ?? Infinity) - (b.frame.modelYear ?? Infinity) ||
          a.frame.name.length - b.frame.name.length
        );
      });
    if (candidates.length > 0) {
      const frame = candidates[0].frame;
      result.set(frame.id, zi);
      usedZi.add(zi);
      usedFrames.add(frame.id);
    }
  }
  const frames: ZiFrame[] = bikeFrames.map((f) => ({
    id: f.id,
    name: f.name,
    modelYear: f.modelYear ?? null,
    isTT: f.isTT,
    zi: result.get(f.id) ?? null,
    zi_matched: result.has(f.id),
  }));
  return { frames, unmatchedZi: ziRows.filter((r) => !usedZi.has(r)) };
}

function joinWheels(ziRows: ZiRow[]): {
  wheelsets: Wheelset[];
  unpaired: UnpairedWheel[];
  unmatchedZi: ZiRow[];
} {
  // Pair front/rear by (normalized name, imageName).
  const frontByKey = new Map<string, (typeof bikeFrontWheels)[number]>();
  for (const w of bikeFrontWheels) frontByKey.set(`${normWheelName(w.name)}|${w.imageName}`, w);
  const wheelsets: Wheelset[] = [];
  const unpaired: UnpairedWheel[] = [];
  const usedFront = new Set<number>();
  for (const rear of bikeRearWheels) {
    const front = frontByKey.get(`${normWheelName(rear.name)}|${rear.imageName}`);
    if (front) {
      usedFront.add(front.id);
      wheelsets.push({
        key: `${normWheelName(rear.name)}|${rear.imageName}`,
        front: { id: front.id, name: front.name, imageName: front.imageName },
        rear: { id: rear.id, name: rear.name, imageName: rear.imageName },
        zi: null,
        zi_matched: false,
        join_ambiguous: false,
      });
    } else {
      unpaired.push({
        side: "rear",
        id: rear.id,
        name: rear.name,
        imageName: rear.imageName,
        reason: "no front wheel with same normalized name and imageName",
      });
    }
  }
  for (const front of bikeFrontWheels) {
    if (!usedFront.has(front.id)) {
      unpaired.push({
        side: "front",
        id: front.id,
        name: front.name,
        imageName: front.imageName,
        reason: "no rear wheel with same normalized name and imageName",
      });
    }
  }

  // Match ZI wheelsets by normalized name. Retired ZI entries prefer
  // non-year-suffixed imageNames; current entries prefer year-suffixed.
  const usedZi = new Set<ZiRow>();
  const byNorm = new Map<string, Wheelset[]>();
  for (const ws of wheelsets) byNorm.set(normWheelName(ws.front.name), [...(byNorm.get(normWheelName(ws.front.name)) ?? []), ws]);
  for (const zi of ziRows) {
    const candidates = (byNorm.get(normWheelName(`${zi.make} ${zi.model}`)) ?? [])
      .filter((ws) => !ws.zi_matched);
    if (candidates.length === 0) continue;
    const preferred = candidates.filter((ws) =>
      zi.retired ? !isYearSuffixedImageName(ws.front.imageName) : isYearSuffixedImageName(ws.front.imageName),
    );
    const pick = (preferred.length > 0 ? preferred : candidates)[0];
    pick.zi = zi;
    pick.zi_matched = true;
    pick.join_ambiguous = (preferred.length > 0 ? preferred : candidates).length > 1;
    usedZi.add(zi);
  }
  // Pass 2: token-subset among leftovers. Handles color variants
  // (Wake 6560 White/Lava), depth numbers dropped in zwift-data names
  // (HADRON Ultimate 850/Disc vs HADRON Ultimate Disc), and year vs
  // "Disc" suffixes (Pride On 2025 vs Pride On Disc). Year tokens ignored.
  const wheelTokens = (s: string): string[] =>
    stripWheelAffixes(s)
      .split(/[^a-z0-9]+|(?<=\d)(?=[a-z])|(?<=[a-z])(?=\d)/i)
      .map((t) => t.toLowerCase())
      .filter((t) => t !== "" && !/^20\d\d$/.test(t));
  for (const zi of ziRows) {
    if (usedZi.has(zi)) continue;
    const ziToks = wheelTokens(`${zi.make} ${zi.model}`);
    const candidates = wheelsets
      .filter((ws) => !ws.zi_matched)
      .map((ws) => ({ ws, toks: wheelTokens(ws.front.name) }))
      .filter(({ toks }) =>
        ziToks.every((t) => toks.includes(t)) || toks.every((t) => ziToks.includes(t)),
      )
      .sort((a, b) => {
        const symDiff = (x: string[], y: string[]) =>
          x.filter((t) => !y.includes(t)).length + y.filter((t) => !x.includes(t)).length;
        return symDiff(a.toks, ziToks) - symDiff(b.toks, ziToks);
      });
    if (candidates.length > 0) {
      const pick = candidates[0].ws;
      pick.zi = zi;
      pick.zi_matched = true;
      pick.join_ambiguous = candidates.length > 1;
      usedZi.add(zi);
    }
  }
  return { wheelsets, unpaired, unmatchedZi: ziRows.filter((r) => !usedZi.has(r)) };
}

// --- Geometry (planar in [lat, lng], same approximation as the Phase 0 spike) ---

function pointOnSegment(p: LatLng, a: LatLng, b: LatLng): boolean {
  const cross = (p[0] - a[0]) * (b[1] - a[1]) - (p[1] - a[1]) * (b[0] - a[0]);
  if (Math.abs(cross) > 1e-12) return false;
  return (
    p[0] >= Math.min(a[0], b[0]) - 1e-12 && p[0] <= Math.max(a[0], b[0]) + 1e-12 &&
    p[1] >= Math.min(a[1], b[1]) - 1e-12 && p[1] <= Math.max(a[1], b[1]) + 1e-12
  );
}

function pointInRing(p: LatLng, ring: LatLng[]): boolean {
  for (let i = 0, j = ring.length - 1; i < ring.length; j = i++) {
    if (pointOnSegment(p, ring[j], ring[i])) return true;
  }
  let inside = false;
  for (let i = 0, j = ring.length - 1; i < ring.length; j = i++) {
    const xi = ring[i][0], yi = ring[i][1], xj = ring[j][0], yj = ring[j][1];
    if ((yi > p[1]) !== (yj > p[1]) && p[0] < ((xj - xi) * (p[1] - yi)) / (yj - yi) + xi) {
      inside = !inside;
    }
  }
  return inside;
}

function classifyPoint(p: LatLng, polygons: SurfacePolygon[]): string {
  for (const poly of polygons) {
    if (pointInRing(p, poly.polygon)) return poly.type;
  }
  return "Tarmac";
}

type BBox = { minLat: number; maxLat: number; minLng: number; maxLng: number };

function ringBBox(ring: LatLng[]): BBox {
  let minLat = Infinity, maxLat = -Infinity, minLng = Infinity, maxLng = -Infinity;
  for (const [lat, lng] of ring) {
    minLat = Math.min(minLat, lat); maxLat = Math.max(maxLat, lat);
    minLng = Math.min(minLng, lng); maxLng = Math.max(maxLng, lng);
  }
  return { minLat, maxLat, minLng, maxLng };
}

/** Parameter t along A->B where the segment crosses edge P->Q, or null. */
function segmentCrossingT(a: LatLng, b: LatLng, p: LatLng, q: LatLng): number | null {
  const rx = b[0] - a[0], ry = b[1] - a[1];
  const sx = q[0] - p[0], sy = q[1] - p[1];
  const denom = rx * sy - ry * sx;
  if (Math.abs(denom) < 1e-15) return null; // parallel / collinear
  const t = ((p[0] - a[0]) * sy - (p[1] - a[1]) * sx) / denom;
  const u = ((p[0] - a[0]) * ry - (p[1] - a[1]) * rx) / denom;
  if (t < 0 || t > 1 || u < 0 || u > 1) return null;
  return t;
}

function preprocessStream(stream: Stream, polygons: SurfacePolygon[]): PreprocessedSegment[] {
  if (!(stream.latlng.length === stream.distance.length && stream.distance.length === stream.altitude.length)) {
    throw new Error("Stream arrays are not aligned");
  }
  const prepared = polygons.map((poly) => ({ ...poly, bbox: ringBBox(poly.polygon) }));
  const out: PreprocessedSegment[] = [];
  for (let i = 1; i < stream.latlng.length; i++) {
    const dDelta = stream.distance[i] - stream.distance[i - 1];
    if (dDelta <= 0) continue; // drop zero-length steps (duplicate distance values)
    const a = stream.latlng[i - 1], b = stream.latlng[i];
    const ts = new Set<number>([0, 1]);
    for (const poly of prepared) {
      if (b[0] < poly.bbox.minLat || b[0] > poly.bbox.maxLat || b[1] < poly.bbox.minLng || b[1] > poly.bbox.maxLng) {
        // segment endpoint outside bbox: still may cross if the other end is inside
        if (a[0] < poly.bbox.minLat || a[0] > poly.bbox.maxLat || a[1] < poly.bbox.minLng || a[1] > poly.bbox.maxLng) continue;
      }
      const ring = poly.polygon;
      for (let e = 0, j = ring.length - 1; e < ring.length; j = e++) {
        const t = segmentCrossingT(a, b, ring[j], ring[e]);
        if (t !== null) ts.add(t);
      }
    }
    const sorted = [...ts].sort((x, y) => x - y);
    for (let k = 1; k < sorted.length; k++) {
      const t0 = sorted[k - 1], t1 = sorted[k];
      if (t1 - t0 < 1e-9) continue;
      const distance_m = dDelta * (t1 - t0);
      const elevation_start_m = stream.altitude[i - 1] + (stream.altitude[i] - stream.altitude[i - 1]) * t0;
      const elevation_end_m = stream.altitude[i - 1] + (stream.altitude[i] - stream.altitude[i - 1]) * t1;
      const mid: LatLng = [
        a[0] + (b[0] - a[0]) * ((t0 + t1) / 2),
        a[1] + (b[1] - a[1]) * ((t0 + t1) / 2),
      ];
      out.push({
        distance_m,
        gradient: (elevation_end_m - elevation_start_m) / distance_m,
        surface: classifyPoint(mid, prepared),
        elevation_start_m,
        elevation_end_m,
      });
    }
  }
  return out;
}

function buildPreprocessed(
  entries: { kind: "route" | "segment"; slug: string; world: string; distanceKm: number }[],
  streamsBySlug: Record<string, Stream | undefined>,
  surfaces: Record<string, SurfacePolygon[]>,
): Record<string, PreprocessedEntry> {
  const result: Record<string, PreprocessedEntry> = {};
  for (const entry of entries) {
    const stream = streamsBySlug[entry.slug];
    if (!stream) {
      result[entry.slug] = {
        kind: entry.kind,
        world: entry.world,
        distance_m: null,
        metadata_distance_km: entry.distanceKm,
        lead_in_included: false,
        segments: null,
        fallback: "no_stream",
      };
      continue;
    }
    const segmentsOut = preprocessStream(stream, surfaces[entry.world] ?? []);
    const total = segmentsOut.reduce((sum, s) => sum + s.distance_m, 0);
    if (Math.abs(total - stream.distance.at(-1)!) > 0.001) {
      throw new Error(`Preprocessed distance sum ${total} != stream final ${stream.distance.at(-1)} for ${entry.slug}`);
    }
    result[entry.slug] = {
      kind: entry.kind,
      world: entry.world,
      distance_m: stream.distance.at(-1)!,
      metadata_distance_km: entry.distanceKm,
      lead_in_included: stream.distance.at(-1)! / 1000 - entry.distanceKm > 1,
      segments: segmentsOut,
      fallback: null,
    };
  }
  return result;
}

async function main(): Promise<void> {
  await mkdir(DATA_DIR, { recursive: true });

  console.log("Fetching ZwiftMap worldConfigs (pinned commit)…");
  const surfaces = await fetchWorldConfigs();

  console.log("Fetching ZwiftInsider /crr, /frames, /wheels…");
  const [crrHtml, framesHtml, wheelsHtml] = await Promise.all([
    fetchText(ZI.crr),
    fetchText(ZI.frames),
    fetchText(ZI.wheels),
  ]);
  const crrTables = parseTables(crrHtml);
  if (crrTables.length === 0) throw new Error("No Crr table found on /crr");
  const crrHeader = crrTables[0][0].cells.map((c) => c.toLowerCase());
  const crr: Record<string, Record<string, number>> = {};
  for (const row of crrTables[0].slice(1)) {
    const surface = CRR_SURFACE_MAP[row.cells[0]] ?? row.cells[0];
    crr[surface] = {
      Road: parseNumber(row.cells[crrHeader.indexOf("road crr")]) ?? NaN,
      Gravel: parseNumber(row.cells[crrHeader.indexOf("gravel crr")]) ?? NaN,
      MTB: parseNumber(row.cells[crrHeader.indexOf("mtb crr")]) ?? NaN,
    };
  }
  for (const [surface, values] of Object.entries(crr)) {
    if (Object.values(values).some((v) => !Number.isFinite(v))) {
      throw new Error(`Unparseable Crr values for ${surface}: ${JSON.stringify(values)}`);
    }
  }
  const framesParsed = parseZiRows(framesHtml, ZI.frames);
  const wheelsParsed = parseZiRows(wheelsHtml, ZI.wheels);

  console.log("Joining bikes…");
  const { frames, unmatchedZi: unmatchedZiFrames } = joinFrames(framesParsed.rows);
  const { wheelsets, unpaired, unmatchedZi: unmatchedZiWheels } = joinWheels(wheelsParsed.rows);

  console.log("Fetching ZwiftInsider detail pages (ZIMetrics + performance charts)…");
  const detailFailures = await enrichZiDetails([
    ...frames.filter((f) => f.zi).map((f) => f.zi!),
    ...wheelsets.filter((w) => w.zi).map((w) => w.zi!),
  ]);
  for (const url of detailFailures) console.warn(`  detail fetch failed: ${url}`);

  console.log("Preprocessing routes and segments…");
  const preprocessed = buildPreprocessed(
    [
      ...routes.map((r) => ({ kind: "route" as const, slug: r.slug, world: r.world, distanceKm: r.distance })),
      ...segments.map((s) => ({ kind: "segment" as const, slug: s.slug, world: s.world, distanceKm: s.distance })),
    ],
    { ...routeStreams, ...segmentStreams },
    surfaces,
  );

  const sortedPreprocessed: Record<string, PreprocessedEntry> = {};
  for (const slug of Object.keys(preprocessed).sort()) sortedPreprocessed[slug] = preprocessed[slug];

  const surfaceCoverage: Record<string, Record<string, number>> = {};
  for (const [slug, entry] of Object.entries(sortedPreprocessed)) {
    if (!entry.segments) continue;
    const coverageM: Record<string, number> = {};
    for (const seg of entry.segments) {
      coverageM[seg.surface] = (coverageM[seg.surface] ?? 0) + seg.distance_m;
    }
    surfaceCoverage[slug] = Object.fromEntries(
      Object.entries(coverageM).map(([surface, m]) => [surface, Math.round((m / 1000) * 1000) / 1000]),
    );
  }

  const coverageReport = {
    worlds: worlds.map((w) => w.slug),
    routes: {
      total: routes.length,
      with_stream: routes.filter((r) => routeStreams[r.slug]).length,
      without_stream: routes.filter((r) => !routeStreams[r.slug]).map((r) => r.slug),
      cycling: routes.filter((r) => r.sports.includes("cycling")).length,
      running_only: routes.filter((r) => !r.sports.includes("cycling")).length,
    },
    segments: {
      total: segments.length,
      with_stream: segments.filter((s) => segmentStreams[s.slug]).length,
      without_stream: segments.filter((s) => !segmentStreams[s.slug]).map((s) => s.slug),
    },
    polygons: {
      total: Object.values(surfaces).reduce((sum, p) => sum + p.length, 0),
      per_world: Object.fromEntries(
        Object.entries(surfaces)
          .sort(([a], [b]) => a.localeCompare(b))
          .map(([world, polys]) => [world, polys.length]),
      ),
    },
    bikes: {
      frames: { total: frames.length, zi_matched: frames.filter((f) => f.zi_matched).length },
      wheelsets: {
        total: wheelsets.length,
        zi_matched: wheelsets.filter((w) => w.zi_matched).length,
        join_ambiguous: wheelsets.filter((w) => w.join_ambiguous).length,
      },
      unpaired_wheels: unpaired.length,
      unmatched_zi_frames: unmatchedZiFrames.length,
      unmatched_zi_wheels: unmatchedZiWheels.length,
      detail: {
        frames_with_performance: frames.filter((f) => f.zi?.detail?.performance).length,
        wheelsets_with_performance: wheelsets.filter((w) => w.zi?.detail?.performance).length,
        failures: detailFailures,
      },
    },
    surface_coverage_km: surfaceCoverage,
  };

  const manifest = {
    generated_at: new Date().toISOString(),
    sources: {
      zwift_data: {
        version: zwiftDataPkg.version,
        package: "zwift-data",
        repository: "https://github.com/andipaetzold/zwift-data",
      },
      zwiftmap: {
        commit: ZWIFTMAP_COMMIT,
        repository: "https://github.com/andipaetzold/zwiftmap",
        files: Object.keys(WORLD_FILES).map((f) => `${f}.ts`),
      },
      zwiftinsider: {
        crr: { url: ZI.crr, last_updated: parseZiLastUpdated(crrHtml) },
        frames: { url: ZI.frames, last_updated: framesParsed.lastUpdated },
        wheels: { url: ZI.wheels, last_updated: wheelsParsed.lastUpdated },
      },
    },
    crr_surface_mapping: CRR_SURFACE_MAP,
    reference_setup: { frame: "Zwift Steel", wheelset: "Zwift Baseline Wheels" },
    notes: [
      "Stream is authoritative for geometry; metadata distance reported separately.",
      "lead_in_included is true when stream final distance exceeds metadata distance by >1 km.",
      "Zero-length stream steps (duplicate distance values) are dropped during preprocessing.",
      "Surface classification uses segment-polygon intersections (Phase 0 decision); first match wins, default Tarmac.",
      "Unmatched ZwiftInsider entries are listed in bikes.json unmatched_zi_*; unmatched zwift-data bikes have zi_matched=false.",
    ],
    counts: {
      routes: routes.length,
      segments: segments.length,
      worlds: worlds.length,
      polygons: coverageReport.polygons.total,
      frames: frames.length,
      wheelsets: wheelsets.length,
    },
  };

  console.log("Writing data/…");
  await writeJson("zwift-data.json", {
    worlds,
    routes,
    segments,
    bikeFrames,
    bikeFrontWheels,
    bikeRearWheels,
    streams: { routes: routeStreams, segments: segmentStreams },
  });
  await writeJson("surfaces.json", surfaces);
  await writeJson("bikes.json", {
    crr,
    frames,
    wheelsets,
    unpaired_wheels: unpaired,
    unmatched_zi_frames: unmatchedZiFrames,
    unmatched_zi_wheels: unmatchedZiWheels,
  });
  await writeJson("routes-preprocessed.json", sortedPreprocessed);
  await writeJson("coverage-report.json", coverageReport);
  await writeJson("manifest.json", manifest);

  console.log(
    `Done: ${routes.length} routes, ${segments.length} segments, ` +
      `${coverageReport.polygons.total} polygons, ${frames.length} frames, ${wheelsets.length} wheelsets.`,
  );
}

main().catch((err) => {
  console.error("Export failed:", err);
  process.exit(1);
});
