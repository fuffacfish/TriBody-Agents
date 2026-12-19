/* TriBody 3D Optical-Volume Orbital Visualizer
 * Renders three customizable planetary agents, pulsing activity rings,
 * Bezier light-stream handoffs, and 3D orbiting session satellites.
 *
 * Performance architecture:
 * - Zero per-segment ctx.clip('evenodd'): uses a 4-bucket painter's algorithm
 *   interleaved around the 3 depth-sorted spheres with analytic ray-circle
 *   edge clipping and batched Canvas 2D strokes.
 * - Pre-baked sphere textures and radial glow sprites.
 * - Adaptive frame pacing (60fps during drag/inertia, when focused, or when unfocused with activity,
 *   30fps when unfocused and idle, 0fps when hidden / offscreen / collapsed) using setTimeout
 *   between throttled frames so Chromium avoids 120Hz VSync wakeups.
 * - Cached DOM measurements & transform-only positioning to eliminate layout thrashing.
 */
(() => {
  'use strict';

  const DEFAULT_MODELS = {
    hub: { id: 'hub', name: 'Hub', provider: 'Gemini', role_en: 'Coordinate & Verify', role_zh: '中枢调度与验收', color: '#3B82F6', accent: '#7C3AED', radius: 0.59, at: [0, -0.20, 0] },
    executor: { id: 'executor', name: 'Executor', provider: 'Codex', role_en: 'Execute & Deliver', role_zh: '主力执行与交付', color: '#10A37F', accent: '#34D399', radius: 0.31, at: [0, -0.20, -1.35] },
    advisor: { id: 'advisor', name: 'Advisor', provider: 'Claude', role_en: 'Consult on Gates', role_zh: '关键关口顾问', color: '#D97757', accent: '#FFB547', radius: 0.34, at: [0, 1.24, -0.10] },
  };

  const esc = v => String(v ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  function formatModel(raw) {
    if (raw === 'deepseek-chat' || raw === 'deepseek-flash' || raw === 'DeepSeek-V4.1-Flash') return 'DeepSeek-V4.1-Flash';
    if (raw === 'deepseek-reasoner' || raw === 'DeepSeek-V4-Pro') return 'DeepSeek-V4-Pro';
    const gpt = /^gpt-(\d+(?:\.\d+)?)-(sol|astra)$/i.exec(raw);
    if (gpt) return `${gpt[2].toLowerCase() === 'sol' ? 'Sol' : 'Astra'} ${gpt[1]}`;
    const gemini = /^gemini-(\d+(?:\.\d+)?)-neon(?:-(?:low|medium|high|xhigh))?$/i.exec(raw);
    if (gemini) return `Gemini ${gemini[1]} Neon`;
    const claude = /^claude-(opus|sonnet|haiku)(?:-(\d+(?:[-.]\d+)?))?(?:-(?:low|medium|high|xhigh))?$/i.exec(raw);
    if (claude) {
      const family = claude[1][0].toUpperCase() + claude[1].slice(1).toLowerCase();
      return `Claude ${family}${claude[2] ? ` ${claude[2].replace('-', '.')}` : ''}`;
    }
    return raw || '';
  }
  const bezier = (a, c, b) => t => {
    const u = 1 - t;
    return a.map((v, i) => u * u * v + 2 * u * t * c[i] + t * t * b[i]);
  };

  window.TriBodyOrbit = {
    mount(root, options = {}) {
      const i18n = window.TriBodyI18n;
      const t = k => i18n.t(k);
      const models = structuredClone(DEFAULT_MODELS);

      root.classList.add('orbit-view');
      root.innerHTML = `
        <header>
          <span class="orbit-wordmark" data-i18n="orbitTitle"></span>
          <span class="orbit-sync" role="status"></span>
        </header>
        <div class="orbit-stage">
          <span class="orbit-demo-badge" data-i18n="orbitDemo" hidden></span>
          <canvas tabindex="0"></canvas>
          <div class="orbit-nodes"></div>
          <div class="orbit-route-labels" aria-hidden="true">
            <span data-route="dispatch" data-i18n="routeDispatch"></span>
            <span data-route="receipt" data-i18n="routeReceipt"></span>
            <span data-route="consult" data-i18n="routeConsult"></span>
          </div>
          <div class="orbit-toolbar">
            <div class="orbit-help orbit-help-intro">
              <button type="button" class="orbit-info" aria-describedby="${esc(root.id)}-hint">ⓘ</button>
              <p class="orbit-hint" id="${esc(root.id)}-hint" role="tooltip" data-i18n="orbitHint"></p>
            </div>
            <div class="orbit-tools">
              <button type="button" data-action="reset" data-i18n="orbitReset"></button>
              <button type="button" data-action="in" aria-label="Zoom in">+</button>
              <button type="button" data-action="out" aria-label="Zoom out">−</button>
              <button type="button" data-action="pause"></button>
            </div>
          </div>
        </div>
        <aside class="orbit-card" hidden>
          <button type="button" class="orbit-close" aria-label="Close">×</button>
          <div class="orbit-card-content" aria-live="polite"></div>
        </aside>
      `;

      const $ = s => root.querySelector(s);
      const canvas = $('canvas');
      const ctx = canvas.getContext('2d');
      const nodesLayer = $('.orbit-nodes');
      const card = $('.orbit-card');
      const syncEl = $('.orbit-sync');
      const demoBadge = $('.orbit-demo-badge');
      const stage = $('.orbit-stage');
      const help = $('.orbit-help');
      setTimeout(() => help.classList.remove('orbit-help-intro'), 3000);
      const routeEls = {
        dispatch: $('[data-route="dispatch"]'),
        receipt: $('[data-route="receipt"]'),
        consult: $('[data-route="consult"]'),
      };

      let state = null;
      let selected = null;
      let offline = false;
      let dirty = true;
      let paused = matchMedia('(prefers-reduced-motion: reduce)').matches;
      const defaultView = { yaw: -0.18, pitch: -0.18 - Math.PI / 36, zoom: 1.0 };
      let { yaw, pitch, zoom } = defaultView;
      let panX = 0;
      let panY = 0;
      let velocity = 0;
      let tiltVelocity = 0;
      let clock = 0;
      let previous = 0;
      let frameId = 0;
      let timerId = 0;
      let drag = null;
      let suppressClick = false;
      let isInView = true;
      let windowFocused = typeof document.hasFocus === 'function' ? document.hasFocus() : true;
      let points = [];
      let sinYaw = 0;
      let cosYaw = 1;
      let sinPitch = 0;
      let cosPitch = 1;
      let baseScale = 1;

      const textures = new Map();
      const glowSprites = new Map();
      const nodeButtons = {};
      const nodeSizes = {};
      const lastNodePos = {};
      const lastButtonHtml = {};
      const lastRouteState = {};
      let lastActivePulses = null;

      // 4 depth buckets interleaved around the 3 depth-sorted spheres
      const buckets = [0, 1, 2, 3].map(() => ({ strokes: new Map(), dots: [] }));

      for (const [id, m] of Object.entries(models)) {
        const b = document.createElement('button');
        b.type = 'button';
        b.dataset.node = id;
        // The frame loop owns horizontal easing and follows the live projection.
        b.style.transition = 'none';
        b.style.setProperty('--node-color', m.color);
        b.innerHTML = `<strong>${esc(m.name)}</strong><small>${esc(m.provider)}</small>`;
        b.onclick = () => choose(id);
        nodesLayer.append(b);
        nodeButtons[id] = b;
        nodeSizes[id] = { w: 96, h: 40 };
        lastNodePos[id] = { tx: NaN, ty: NaN, zi: '' };
      }

      const A = models.hub.at;
      const B = models.executor.at;
      const C = models.advisor.at;

      const mainOrbit = u => {
        const a = u * Math.PI * 2;
        const z = 1.38 * Math.sin(a);
        return [1.96 * Math.cos(a), A[1] + z * Math.sin(Math.PI / 10), z * Math.cos(Math.PI / 10)];
      };

      const tracks = {
        main: mainOrbit,
        dispatch: u => bezier(A, [B[0] * 0.5, B[1] + 0.34, B[2] * 0.5], B)(u),
        receipt: u => bezier(B, [B[0] * 0.5, B[1] - 0.32, B[2] * 0.5], A)(u),
        consultHub: u => bezier(A, [-0.28, (A[1] + C[1]) * 0.52, -0.16], C)(u),
        consultExec: u => bezier(B, [B[0] * 0.35, 0.85, B[2] * 0.35], C)(u),
      };

      function ring(center, r, tilt, turn = 0) {
        const sinTilt = Math.sin(tilt);
        const cosTilt = Math.cos(tilt);
        const sinTurn = Math.sin(turn);
        const cosTurn = Math.cos(turn);
        return u => {
          const a = u * Math.PI * 2;
          const x = r * Math.cos(a);
          const z = r * Math.sin(a);
          const y = z * sinTilt;
          const zz = z * cosTilt;
          return [
            center[0] + x * cosTurn - y * sinTurn,
            center[1] + x * sinTurn + y * cosTurn,
            center[2] + zz,
          ];
        };
      }

      function updateCamera(w, h) {
        sinYaw = Math.sin(yaw);
        cosYaw = Math.cos(yaw);
        sinPitch = Math.sin(pitch);
        cosPitch = Math.cos(pitch);
        baseScale = Math.min(w / 5.7, h / 3.55) * zoom * 9;
      }

      function project(v, w, h) {
        const vx = v[0];
        const vy = v[1];
        const vz = v[2];
        const cx = vx * cosYaw + vz * sinYaw;
        const z1 = -vx * sinYaw + vz * cosYaw;
        const cy = vy * cosPitch - z1 * sinPitch;
        const cz = vy * sinPitch + z1 * cosPitch;
        const scale = baseScale / (9 + cz);
        return {
          x: w * 0.5 + panX + cx * scale,
          y: h * 0.54 + panY - cy * scale,
          z: cz,
          cx,
          cy,
          scale,
        };
      }

      function isOccludedBy(x, y, z, p) {
        const dx = x - p.x;
        const dy = y - p.y;
        const d2 = dx * dx + dy * dy;
        if (d2 >= p.r2) return false;
        return z > p.z - Math.sqrt(p.r2 - d2) / p.scale;
      }

      function occluded(x, y, z) {
        for (let i = 0; i < points.length; i++) {
          if (isOccludedBy(x, y, z, points[i])) return true;
        }
        return false;
      }

      function clipOutOfCircle(inX, inY, outX, outY, p) {
        const dx = outX - inX;
        const dy = outY - inY;
        const fx = inX - p.x;
        const fy = inY - p.y;
        const a = dx * dx + dy * dy;
        if (a < 1e-6) return null;
        const b = 2 * (fx * dx + fy * dy);
        const c = fx * fx + fy * fy - p.r2;
        const disc = b * b - 4 * a * c;
        if (disc < 0) return null;
        const rootT = (-b + Math.sqrt(disc)) / (2 * a);
        if (rootT <= 0 || rootT >= 1) return null;
        return [inX + rootT * dx, inY + rootT * dy];
      }

      function bucketOf(z) {
        if (z > points[0].z) return 0;
        if (z > points[1].z) return 1;
        if (z > points[2].z) return 2;
        return 3;
      }

      function addStrokeSeg(bucketIdx, color, width, alpha, ax, ay, bx, by) {
        const qAlpha = Math.round(alpha * 100) / 100;
        if (qAlpha <= 0.01) return;
        const key = `${color}|${width}|${qAlpha}`;
        const map = buckets[bucketIdx].strokes;
        let batch = map.get(key);
        if (!batch) {
          batch = { color, width, alpha: qAlpha, segs: [] };
          map.set(key, batch);
        }
        batch.segs.push(ax, ay, bx, by);
      }

      function getGlowSprite(color, isDark) {
        const key = `${color}:${isDark ? 1 : 0}`;
        let sprite = glowSprites.get(key);
        if (!sprite) {
          const size = 64;
          const half = size / 2;
          const outer = 30;
          sprite = document.createElement('canvas');
          sprite.width = size;
          sprite.height = size;
          const c = sprite.getContext('2d');
          const g = c.createRadialGradient(half, half, 0, half, half, outer);
          g.addColorStop(0, color);
          g.addColorStop(0.28, color + 'b0');
          g.addColorStop(1, color + '00');
          c.fillStyle = g;
          c.beginPath();
          c.arc(half, half, outer, 0, Math.PI * 2);
          c.fill();
          c.fillStyle = isDark ? '#eaffff' : color;
          c.beginPath();
          c.arc(half, half, outer * (0.6 / 3.4), 0, Math.PI * 2);
          c.fill();
          glowSprites.set(key, sprite);
        }
        return sprite;
      }

      function glowDot(p, r, color, alpha, coreAccent = null) {
        if (occluded(p.x, p.y, p.z)) return;
        const b = bucketOf(p.z);
        buckets[b].dots.push({ x: p.x, y: p.y, r, color, alpha, coreAccent });
      }

      function drawCurve(pathFn, w, h, color, { alpha = 1, width = 1, dashed = false, samples = 48 } = {}) {
        let prev = project(pathFn(0), w, h);
        for (let i = 0; i < samples; i++) {
          const next = project(pathFn((i + 1) / samples), w, h);
          if (dashed && i % 4 >= 2) {
            prev = next;
            continue;
          }
          let ax = prev.x;
          let ay = prev.y;
          let bx = next.x;
          let by = next.y;
          const depth = (prev.z + next.z) * 0.5;
          const bIdx = bucketOf(depth);

          // Spheres with index >= bIdx are drawn AFTER this bucket and naturally occlude it.
          // Only clip against spheres already drawn (index < bIdx) whose front cap bulges closer.
          let hidden = false;
          for (let s = 0; s < bIdx; s++) {
            const sp = points[s];
            const occA = isOccludedBy(ax, ay, prev.z, sp);
            const occB = isOccludedBy(bx, by, next.z, sp);
            if (occA && occB) {
              hidden = true;
              break;
            }
            if (occA) {
              const clipped = clipOutOfCircle(ax, ay, bx, by, sp);
              if (!clipped) { hidden = true; break; }
              ax = clipped[0];
              ay = clipped[1];
            } else if (occB) {
              const clipped = clipOutOfCircle(bx, by, ax, ay, sp);
              if (!clipped) { hidden = true; break; }
              bx = clipped[0];
              by = clipped[1];
            } else if (isOccludedBy((ax + bx) * 0.5, (ay + by) * 0.5, depth, sp)) {
              hidden = true;
              break;
            }
          }

          if (!hidden) {
            const segAlpha = alpha * (depth > 0 ? 0.62 : 1);
            addStrokeSeg(bIdx, color, width, segAlpha, ax, ay, bx, by);
          }
          prev = next;
        }
      }

      function sphere(p, r, color) {
        const m = models[p.id];
        const hubPt = points.find(q => q.id === 'hub');
        let angle = -2.3;
        let lz = 0.65;
        let phase = 0;
        if (p.id === 'executor' && hubPt) {
          angle = Math.atan2(hubPt.y - p.y, hubPt.x - p.x);
          const dist = Math.hypot(B[0] - A[0], B[1] - A[1], B[2] - A[2]) || 1;
          lz = Math.max(-0.95, Math.min(0.95, (p.z - hubPt.z) / dist));
          phase = Math.round((lz + 1) * 16);
          lz = phase / 16 - 1;
        }
        const key = `${color}:${m.accent}:${phase}`;
        if (!textures.has(key)) {
          const tile = document.createElement('canvas');
          tile.width = tile.height = 256;
          const c = tile.getContext('2d');
          const img = c.createImageData(256, 256);
          const base = [1, 3, 5].map(i => parseInt(color.slice(i, i + 2), 16));
          const acc = [1, 3, 5].map(i => parseInt(m.accent.slice(i, i + 2), 16));
          const lx = Math.sqrt(Math.max(0, 1 - lz * lz));
          for (let y = 0; y < 256; y++) {
            for (let x = 0; x < 256; x++) {
              const nx = (x - 127.5) / 112;
              const ny = (y - 127.5) / 112;
              const rr = nx * nx + ny * ny;
              if (rr > 1) continue;
              const nz = Math.sqrt(1 - rr);
              const lit = Math.max(0, nx * lx + nz * lz);
              const rim = Math.pow(1 - nz, 3) * 0.28;
              const spec = Math.pow(Math.max(0, nx * lx * 0.5 + nz * (0.5 + lz * 0.5)), 28) * 0.4;
              const idx = (y * 256 + x) * 4;
              for (let k = 0; k < 3; k++) {
                img.data[idx + k] = Math.min(
                  255,
                  (base[k] * (0.4 + 0.6 * nz) + acc[k] * (1 - nz) * 0.45) * (0.2 + 0.8 * lit) + rim * acc[k] + spec * 255
                );
              }
              img.data[idx + 3] = Math.min(255, (1 - Math.sqrt(rr)) * 112 * 255);
            }
          }
          c.putImageData(img, 0, 0);
          textures.set(key, tile);
        }
        ctx.save();
        ctx.translate(p.x, p.y);
        ctx.rotate(angle);
        ctx.drawImage(textures.get(key), -r * 256 / 224, -r * 256 / 224, r * 256 / 112, r * 256 / 112);
        ctx.restore();
      }

      // Batched front-hemisphere wireframe drawn right on top of its sphere (2 strokes per planet, 0 clips)
      function drawGlobeGrid(p, w, h) {
        const m = models[p.id];
        const spin = clock / 18000;
        const cosSpin = Math.cos(spin);
        const sinSpin = Math.sin(spin);
        const ax = m.at[0];
        const ay = m.at[1];
        const az = m.at[2];
        const rad = m.radius;

        const projectLocal = (lx, ly, lz) => project([
          ax + lx * cosSpin + lz * sinSpin,
          ay + ly,
          az - lx * sinSpin + lz * cosSpin,
        ], w, h);

        const isFront = q => (
          (q.cx - p.cx) * (-q.cx)
          + (q.cy - p.cy) * (-q.cy)
          + (q.z - p.z) * (-9 - q.z)
        ) > -0.01;

        ctx.save();
        ctx.lineWidth = 0.6;

        // Latitudes (1 batched stroke)
        ctx.globalAlpha = 0.2;
        ctx.strokeStyle = '#cce7ff';
        ctx.beginPath();
        const latSamples = 36;
        for (const lat of [-0.5, 0, 0.5]) {
          const rr = rad * Math.sqrt(1 - lat * lat);
          const ly = rad * lat;
          let prev = projectLocal(rr, ly, 0);
          let prevFront = isFront(prev);
          for (let i = 1; i <= latSamples; i++) {
            const a = (i / latSamples) * Math.PI * 2;
            const cur = projectLocal(rr * Math.cos(a), ly, rr * Math.sin(a));
            const curFront = isFront(cur);
            if (prevFront && curFront) {
              ctx.moveTo(prev.x, prev.y);
              ctx.lineTo(cur.x, cur.y);
            }
            prev = cur;
            prevFront = curFront;
          }
        }
        ctx.stroke();

        // Longitudes (1 batched stroke)
        ctx.globalAlpha = 0.16;
        ctx.strokeStyle = '#dceaff';
        ctx.beginPath();
        const lonSamples = 32;
        for (let i = 0; i < 6; i++) {
          const phi = i * Math.PI / 6;
          const cosPhi = Math.cos(phi);
          const sinPhi = Math.sin(phi);
          let prev = projectLocal(rad * cosPhi, 0, rad * sinPhi);
          let prevFront = isFront(prev);
          for (let j = 1; j <= lonSamples; j++) {
            const a = (j / lonSamples) * Math.PI * 2;
            const ca = Math.cos(a);
            const cur = projectLocal(rad * ca * cosPhi, rad * Math.sin(a), rad * ca * sinPhi);
            const curFront = isFront(cur);
            if (prevFront && curFront) {
              ctx.moveTo(prev.x, prev.y);
              ctx.lineTo(cur.x, cur.y);
            }
            prev = cur;
            prevFront = curFront;
          }
        }
        ctx.stroke();
        ctx.restore();
      }

      function drawSatellites(id, nodeData, w, h) {
        const sats = nodeData?.satellites || [];
        if (!sats.length) return;
        const m = models[id];
        const count = Math.min(sats.length, 6);
        const satRingR = m.radius + 0.24;
        const tilt = id === 'hub' ? 0.55 : id === 'executor' ? -0.48 : 0.35;
        const turn = id === 'hub' ? -0.35 : id === 'executor' ? 0.42 : 0.18;
        const satPath = ring(m.at, satRingR, tilt, turn);

        drawCurve(satPath, w, h, m.accent, { alpha: 0.34, width: 0.9, dashed: true, samples: 44 });

        for (let i = 0; i < count; i++) {
          const phase = ((clock / (7500 + i * 900)) + i / count) % 1;
          const sp = project(satPath(phase), w, h);
          glowDot(sp, 3.0, m.accent, 0.95, m.accent);
        }
      }

      function linkActive(src, tgt) {
        if (offline || !state?.links) return false;
        return state.links.some(l => l.source === src && l.target === tgt && l.active);
      }

      function drawLightStream(pathFn, color, src, tgt, w, h, phaseOffset = 0) {
        if (!linkActive(src, tgt)) return false;
        const light = document.documentElement.dataset.theme !== 'dark';
        const ink = light ? ({ hub: '#2563eb', executor: '#059669', advisor: '#b45309' }[src] || color) : color;
        drawCurve(pathFn, w, h, ink, { alpha: light ? 0.14 : 0.16, width: 7.5, samples: 44 });
        drawCurve(pathFn, w, h, ink, { alpha: 0.78, width: 1.7, samples: 44 });

        for (const [id, offset] of [[src, 0], [tgt, 0.5]]) {
          const m = models[id];
          for (let i = 0; i < 2; i++) {
            const p = (clock / 2200 + offset + i * 0.5) % 1;
            drawCurve(ring(m.at, m.radius + 0.07 + p * 0.24, 0.42), w, h, ink, { alpha: (1 - p) * 0.46, width: 1.3, samples: 36 });
          }
        }

        const head = (clock / 3600 + phaseOffset) % 1;
        for (let j = 11; j >= 0; j--) {
          const u = head - j * 0.014;
          if (u < 0) continue;
          glowDot(project(pathFn(u), w, h), j === 0 ? 2.7 : 1.5, ink, (1 - j / 12) * 0.9);
        }
        return true;
      }

      function flushBucket(bucket, isDark) {
        for (const batch of bucket.strokes.values()) {
          const segs = batch.segs;
          if (!segs.length) continue;
          ctx.globalAlpha = batch.alpha;
          ctx.strokeStyle = batch.color;
          ctx.lineWidth = batch.width;
          ctx.beginPath();
          for (let i = 0; i < segs.length; i += 4) {
            ctx.moveTo(segs[i], segs[i + 1]);
            ctx.lineTo(segs[i + 2], segs[i + 3]);
          }
          ctx.stroke();
        }
        const dots = bucket.dots;
        for (let i = 0; i < dots.length; i++) {
          const d = dots[i];
          const sprite = getGlowSprite(d.color, isDark);
          const rad = d.r * 3.4;
          ctx.globalAlpha = d.alpha;
          ctx.drawImage(sprite, d.x - rad, d.y - rad, rad * 2, rad * 2);
          if (d.coreAccent) {
            ctx.globalAlpha = 1;
            ctx.fillStyle = d.coreAccent;
            ctx.strokeStyle = '#ffffffcc';
            ctx.lineWidth = 0.8;
            ctx.beginPath();
            ctx.arc(d.x, d.y, 3.2, 0, Math.PI * 2);
            ctx.fill();
            ctx.stroke();
          }
        }
        ctx.globalAlpha = 1;
      }

      function measureNodeSizes() {
        for (const [id, b] of Object.entries(nodeButtons)) {
          const w = b.offsetWidth;
          const h = b.offsetHeight;
          if (w > 0 && h > 0) {
            nodeSizes[id] = { w, h };
          }
        }
      }

      const labelLayout = new Map();
      function layoutLabels(w, now) {
        const risk = gap => Math.max(0, 22 - gap) + 6 * Math.max(0, -gap);
        let current = 0, busy = false;
        const rows = ['hub', 'advisor', 'executor'].map((id, i) => {
          const p = points.find(point => point.id === id);
          const old = labelLayout.get(id);
          const side = old?.side ?? (i ? 1 : -1);
          if (side > 0) current |= 1 << i;
          if (old && now - old.start < 240) busy = true;
          // Look ahead through fade-out, ignoring jumps and stale samples.
          const dt = old ? now - old.time : 0;
          const dx = old ? p.x - old.x : 0, dy = old ? p.y - old.y : 0;
          const k = !paused && dt > 0 && dt <= 100 && Math.hypot(dx, dy) <= dt
            ? Math.min(160 / dt, 48 / (Math.hypot(dx, dy) || 1)) : 0;
          return { p, old, side, future: { x: p.x + dx * k, y: p.y + dy * k, r: p.r } };
        });

        function candidates(stars) {
          return stars.map((p, i) => {
            const id = rows[i].p.id;
            const { w: lw, h: lh } = nodeSizes[id];
            const gap = id === 'executor' ? 21 : 14;
            const y = p.y - lh / 2, bottom = y + lh;
            return [-1, 1].map(side => {
              const x = p.x + side * (p.r + gap + lw / 2) - lw / 2;
              const right = x + lw;
              let cost = 3 * risk(Math.min(x, w - right));
              for (const q of stars) {
                if (q === p) continue;
                const dx = Math.max(x - q.x, q.x - right, 0);
                const dy = Math.max(y - q.y, q.y - bottom, 0);
                cost += risk(Math.hypot(dx, dy) - q.r);
              }
              return { x, y, right, bottom, cost };
            });
          });
        }
        function score(options, mask) {
          const boxes = options.map((pair, i) => pair[(mask >> i) & 1]);
          let total = 0;
          for (const [i, a] of boxes.entries()) {
            total += a.cost;
            for (let j = 0; j < i; j++) {
              const b = boxes[j];
              total += 2 * risk(Math.max(a.x - b.right, b.x - a.right,
                a.y - b.bottom, b.y - a.bottom));
            }
          }
          return total;
        }
        const live = candidates(rows.map(row => row.p));
        const ahead = candidates(rows.map(row => row.future));
        const costs = [];
        let best = 0;
        for (let mask = 0; mask < 8; mask++) {
          let cost = score(live, mask) + 0.6 * score(ahead, mask);
          rows.forEach(({ old }, i) => {
            if ((mask ^ current) & (1 << i)) {
              cost += old ? (i === 2 ? 9 : 20) + (now - old.start < 400 ? 30 : 0)
                : (i === 2 ? 0.1 : 0.3);
            }
          });
          costs.push(cost);
          if (cost < costs[best]) best = mask;
        }
        // Take the safest first step toward the joint solution, even if
        // neither individual switch alone would improve the layout.
        if (!paused && labelLayout.size) {
          let next;
          for (const bit of [4, 2, 1]) {
            if (busy || !((current ^ best) & bit)) continue;
            const step = current ^ bit;
            if (next === undefined || costs[step] < costs[next]) next = step;
          }
          best = next ?? current;
        }
        return rows.map(({ p, old, side }, i) => {
          const target = (best >> i) & 1 ? 1 : -1;
          const start = paused || !old ? -Infinity : target === side ? old.start : now;
          labelLayout.set(p.id, { side: target, start, x: p.x, y: p.y, time: now });
          const age = now - start;
          const out = age < 100;
          const t = out ? 1 - age / 100 : Math.min(1, (age - 100) / 140);
          const box = live[i][(out ? -target : target) > 0 ? 1 : 0];
          return { p, tx: box.x, ty: box.y, opacity: t * t * (3 - 2 * t) };
        });
      }

      function draw(now) {
        const w = canvas.clientWidth;
        const h = canvas.clientHeight;
        const dpr = Math.min(devicePixelRatio || 1, 1.5);
        if (!w || !h) return;
        const targetW = Math.round(w * dpr);
        const targetH = Math.round(h * dpr);
        if (canvas.width !== targetW || canvas.height !== targetH) {
          canvas.width = targetW;
          canvas.height = targetH;
        }
        ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
        ctx.clearRect(0, 0, w, h);

        updateCamera(w, h);

        const orbitPhase = (0.88 + clock / 44000) % 1;
        B.splice(0, 3, ...mainOrbit(orbitPhase));

        for (let i = 0; i < 4; i++) {
          buckets[i].strokes.clear();
          buckets[i].dots.length = 0;
        }

        const isDark = document.documentElement.dataset.theme === 'dark';
        const light = !isDark;
        const blue = models.hub.color;
        const mint = models.executor.color;
        const amber = models.advisor.color;

        points = Object.entries(models)
          .map(([id, m]) => {
            const pt = project(m.at, w, h);
            const r = pt.scale * m.radius;
            return { id, ...pt, r, r2: r * r };
          })
          .sort((a, b) => b.z - a.z);

        // Primary orbital path & armillary rings
        drawCurve(tracks.main, w, h, light ? '#64748b' : '#94a3b8', { alpha: 0.32, width: 1, samples: 48 });
        for (const [tilt, turn] of [[0.7, 0.4], [-0.65, -0.45]]) {
          const path = ring(A, 0.86, tilt, turn);
          drawCurve(path, w, h, blue, { alpha: 0.52, width: 1, samples: 48 });
          for (let i = 0; i < 48; i++) {
            const u = path(i / 48);
            const k = i % 4 === 0 ? 1.07 : 1.032;
            const v = [A[0] + (u[0] - A[0]) * k, A[1] + (u[1] - A[1]) * k, A[2] + (u[2] - A[2]) * k];
            drawCurve(s => (s === 0 ? u : v), w, h, light ? '#4e6aa2' : '#93c5fd', { alpha: 0.5, width: 0.7, samples: 1 });
          }
        }
        drawCurve(ring(C, 0.50, 0.08), w, h, amber, { alpha: 0.65, width: 1.1, samples: 40 });
        drawCurve(u => mainOrbit(orbitPhase - 0.14 + u * 0.14), w, h, mint, { alpha: 0.48, width: 2.1, samples: 20 });

        // Dispatch and receipt guides are demo-only.
        if (state?.is_demo) {
          drawCurve(tracks.dispatch, w, h, blue, { alpha: 0.28, width: 1, samples: 36 });
          drawCurve(tracks.receipt, w, h, mint, { alpha: 0.28, width: 1, samples: 36 });
        }

        // Active luminous transfer streams
        const dispLit = drawLightStream(tracks.dispatch, blue, 'hub', 'executor', w, h, 0.0);
        const recLit = drawLightStream(tracks.receipt, mint, 'executor', 'hub', w, h, 0.33);
        const consLit = drawLightStream(tracks.consultHub, amber, 'hub', 'advisor', w, h, 0.62)
          || drawLightStream(u => tracks.consultHub(1 - u), amber, 'advisor', 'hub', w, h, 0.18);
        drawLightStream(tracks.consultExec, amber, 'executor', 'advisor', w, h, 0.45);

        // Show the idle Hub–Advisor guide only while connected.
        if (state && !offline && !consLit) {
          drawCurve(tracks.consultHub, w, h, amber, { alpha: light ? 0.36 : 0.26, width: 1, dashed: true, samples: 44 });
        }

        const nodeMeta = new Map();
        const nodesList = state?.nodes || [];
        for (let i = 0; i < points.length; i++) {
          const p = points[i];
          const m = models[p.id];
          const nodeData = nodesList.find(n => n.id === p.id);
          const isWorking = !!(nodeData?.active || linkActive(p.id, 'executor') || linkActive('hub', p.id) || linkActive('advisor', p.id));
          const breath = isWorking ? 0.5 + 0.5 * Math.sin(clock / 950) : 0;
          nodeMeta.set(p.id, { nodeData, isWorking, breath });

          // Independent expanding 3D pulse rings whenever a planet is actively working
          if (nodeData?.active) {
            for (let k = 0; k < 2; k++) {
              const phase = (clock / 2100 + k * 0.5) % 1;
              drawCurve(
                ring(m.at, m.radius + 0.08 + phase * 0.30, 0.44),
                w, h, m.accent,
                { alpha: (1 - phase) * 0.62, width: 1.8, samples: 36 }
              );
            }
          }

          drawSatellites(p.id, nodeData, w, h);

          if (selected === p.id || ['warning', 'critical'].includes(nodeData?.pressure)) {
            const ringCol = nodeData?.pressure === 'critical' ? '#f87171' : nodeData?.pressure === 'warning' ? '#f5a642' : m.color;
            drawCurve(ring(m.at, m.radius + 0.08, 0.35), w, h, ringCol, { alpha: 0.72, width: 1.4, samples: 36 });
          }
        }

        // Painter's algorithm: Bucket 0 -> P0 -> Bucket 1 -> P1 -> Bucket 2 -> P2 -> Bucket 3
        flushBucket(buckets[0], isDark);
        for (let i = 0; i < points.length; i++) {
          const p = points[i];
          const m = models[p.id];
          const { isWorking, breath } = nodeMeta.get(p.id);

          // Soft atmospheric halo behind sphere (no clip needed: sphere covers center, closer spheres draw later)
          const outer = p.r + (isWorking ? 9 + breath * 5 : 3);
          const g = ctx.createRadialGradient(p.x, p.y, p.r * 0.96, p.x, p.y, outer);
          g.addColorStop(0, m.color + (isWorking ? '85' : '45'));
          g.addColorStop(1, m.color + '00');
          ctx.fillStyle = g;
          ctx.beginPath();
          ctx.arc(p.x, p.y, outer, 0, Math.PI * 2);
          ctx.fill();

          sphere(p, p.r, m.color);
          drawGlobeGrid(p, w, h);
          flushBucket(buckets[i + 1], isDark);
        }

        for (const { p, tx, ty, opacity } of layoutLabels(w, now)) {
          const b = nodeButtons[p.id];
          const zi = String(Math.round(100 - p.z * 10));
          const prevPos = lastNodePos[p.id];
          if (opacity !== prevPos.opacity) {
            b.style.opacity = opacity === 1 ? '' : String(opacity);
            prevPos.opacity = opacity;
          }
          if (tx !== prevPos.tx || ty !== prevPos.ty) {
            b.style.transform = `translate3d(${tx}px, ${ty}px, 0)`;
            prevPos.tx = tx;
            prevPos.ty = ty;
          }
          if (zi !== prevPos.zi) {
            b.style.zIndex = zi;
            prevPos.zi = zi;
          }
        }

        const activeStr = nodesList.filter(n => n.active).map(n => n.id).join(',');
        if (activeStr !== lastActivePulses) {
          root.dataset.activePulses = activeStr;
          lastActivePulses = activeStr;
        }

        // Update floating route badges via compositor-only transform
        const labelSpecs = [
          ['dispatch', tracks.dispatch, 0.5, -18, dispLit],
          ['receipt', tracks.receipt, 0.52, 18, recLit],
          ['consult', tracks.consultHub, 0.52, -16, consLit],
        ];
        for (const [key, fn, u, dy, isLit] of labelSpecs) {
          const el = routeEls[key];
          if (!el) continue;
          const lit = !!isLit;
          const prev = lastRouteState[key] || { x: NaN, y: NaN, lit: null };
          if (lit !== prev.lit) {
            el.classList.toggle('lit', lit);
            prev.lit = lit;
          }
          if (lit || Number.isNaN(prev.x)) {
            const pt = project(fn(u), w, h);
            const rx = Math.round(pt.x * 2) / 2;
            const ry = Math.round((pt.y + dy) * 2) / 2;
            if (rx !== prev.x || ry !== prev.y) {
              el.style.transform = `translate3d(${rx}px, ${ry}px, 0) translate(-50%, -50%)`;
              prev.x = rx;
              prev.y = ry;
            }
          }
          lastRouteState[key] = prev;
        }
      }

      function choose(id) {
        selected = id;
        card.hidden = false;
        renderDetail();
        invalidate();
      }

      function renderDetail() {
        for (const [id, b] of Object.entries(nodeButtons)) {
          b.setAttribute('aria-pressed', String(id === selected));
        }
        const n = state?.nodes?.find(item => item.id === selected);
        const content = $('.orbit-card-content');
        if (!n) {
          content.textContent = t(offline ? 'orbitLost' : 'orbitWaiting');
          return;
        }
        const lang = i18n.getLang();
        const provider = n.provider;
        const ds = n.source === 'deepseek_api';
        const pct = ds ? esc(n.balance_display || t(n.key_configured ? 'unknown' : 'dsKey')) : typeof n.remaining_pct === 'number' ? `${n.remaining_pct.toFixed(1)}%` : t('unknown');
        const burn = typeof n.burn_rate_pct_per_h === 'number' ? `${n.burn_rate_pct_per_h.toFixed(1)}%/h` : '—';
        const eta = typeof n.eta_minutes === 'number' ? (n.eta_minutes >= 60 ? `${(n.eta_minutes / 60).toFixed(1)}h` : `${n.eta_minutes}m`) : '—';
        const pKey = { normal: 'pressureNormal', warning: 'pressureWarning', critical: 'pressureCritical' }[n.pressure] || 'pressureUnknown';
        const activity = i18n.activityLabel(n);
        const windows = window.TriBodyCodexQuota.rows(n);
        const unknownChats = n.active_conversation_count === null;
        const exec = n.id === 'executor';
        const [effort, work] = exec ? activityLines(n, lang) : [];
        const satsHtml = exec
          ? (n.titles.length ? `<ul>${n.titles.map(title => `<li>${esc(title)}</li>`).join('')}</ul>` : '')
          : n.satellites?.length
          ? `<ul>${n.satellites.map(s => `<li><strong>${esc(s.id)}</strong> · ${esc(s.label)}</li>`).join('')}</ul>`
          : `<p class="empty-note">${t(unknownChats ? 'unknown' : 'orbitNoSat')}</p>`;

        content.innerHTML = `
          <div class="orbit-card-heading">
            <h2>${esc(n.name)}${provider ? ` · ${esc(provider)}` : ''}</h2>
            <span class="pressure-tag" data-pressure="${esc(n.pressure)}">${ds ? 'API' : t(pKey)}</span>
            <small class="empty-note">${esc(lang === 'zh' ? n.role_zh : n.role_en)} · ${esc(unknownChats ? t('unknown') : n.active ? t('statusInProgress') : (lang === 'zh' ? '空闲' : 'Idle'))}${exec ? '' : ` · ${lang === 'zh' ? '并发' : 'Concurrent'} ${unknownChats ? '—' : Number(n.concurrent) || 0}`}</small>
          </div>
          <dl>
            <div><dt>${t(ds && n.id === 'hub' ? 'dsEntry' : 'model')}</dt><dd>${esc(n.model || t('unknown'))}${exec ? ' · ' + esc(effort) : ''}</dd></div>
            ${ds && n.id !== 'hub' && n.shared_with ? '' : `<div><dt>${t(ds ? 'dsBalance' : 'remaining')}</dt><dd>${pct}</dd></div>`}
            ${ds ? `<div><dt>${t('dsBilling')}</dt><dd>${t('dsMetered')}</dd></div>` : activity || !windows ? `<div><dt>${t(activity ? 'agyActivity' : 'burnRate')}</dt><dd>${activity || burn}</dd></div>` : ''}
            ${ds || windows ? '' : `<div><dt>${t(activity ? 'agyWindow' : 'eta')}</dt><dd>${activity ? esc(i18n.quotaWindow(n)) : eta}</dd></div>`}
            ${exec ? '' : `<div><dt>${t('satellites')}</dt><dd>${unknownChats ? '—' : n.active_session_count ?? i18n.sessionCount(n)}</dd></div>`}
          </dl>
          ${windows}
          <div class="orbit-sats">
            <h3>${exec ? esc(work) : t('orbitSatHeading')}</h3>
            ${satsHtml}
          </div>
          ${options.standalone ? '' : `
            <div class="orbit-actions">
              <button type="button" data-filter-role="${esc(n.id)}">${t('orbitFilterTasks')}</button>
              <button type="button" data-filter-role="">${t('orbitShowAll')}</button>
            </div>
          `}
        `;
      }

      function executorNode(n, snapshot = {}) {
        const tasks = new Map((snapshot.tasks || []).map(t => [t.task_id, t]));
        const runs = new Map([...tasks.values()].filter(t => t.active_run_id)
          .map(t => [t.active_run_id, t.task_id]));
        const ids = new Set();
        const sessions = (snapshot.sessions || []).filter(s => s.role === 'executor' && s.status === 'running');
        let linked = false;
        for (const s of [...sessions, ...(n.satellites || [])]) {
          const id = s.task_id || runs.get(s.session_id || s.id);
          if (!id) continue;
          linked = true;
          const task = tasks.get(id);
          if (!task?.status || task.status === 'in_progress') ids.add(id);
        }
        const count = n.executing_task_count ?? (linked ? ids.size :
          n.active_session_count ?? (sessions.length || n.satellites?.length || 0));
        const titles = snapshot.task_details_hidden || n.task_details_hidden ? [] :
          [...ids].slice(0, count).map(id => tasks.get(id)?.title?.trim() || id);
        return { ...n, executing_task_count: count, titles: [...new Set(titles)] };
      }

      function activityLines(n, lang) {
        const zh = lang === 'zh';
        if (n?.id === 'hub' && 'active_conversation_count' in n) {
          return [(zh ? '活跃对话 ' : 'Active chats ') + (n.active_conversation_count ?? '—')];
        }
        if (n?.id !== 'executor') return [];
        const names = { low: '低', medium: '中', high: '高', xhigh: '超高', max: '最高' };
        const levels = (n.executing_task_count && n.active_efforts || []).map(e =>
          Object.hasOwn(names, e) ? (zh ? names[e] : e) : '—');
        return [
          (zh ? '思考 ' : 'Effort ') + (levels.join('/') || '—'),
          (zh ? '执行任务 ' : 'Running tasks ') + (n.executing_task_count ?? 0),
        ];
      }

      function renderLabels() {
        const lang = i18n.getLang();
        root.querySelectorAll('[data-i18n]').forEach(el => { el.textContent = t(el.dataset.i18n); });
        $('.orbit-info').setAttribute('aria-label', t('orbitHelp'));
        $('[data-action="pause"]').textContent = t(paused ? 'orbitResume' : 'orbitPause');
        demoBadge.hidden = !state?.is_demo;
        syncEl.textContent = offline
          ? t('statusOffline')
          : state?.server_time
            ? `${state.is_demo ? t('statusDemo') : t('statusLive')} · ${new Date(state.server_time).toLocaleTimeString(lang === 'zh' ? 'zh-CN' : 'en-GB')}`
            : t('statusConnecting');

        let labelsChanged = false;
        for (const [id, m] of Object.entries(models)) {
          const b = nodeButtons[id];
          b.style.setProperty('--node-color', m.color);
          const n = state?.nodes?.find(item => item.id === id);
          const code = { hub: 'Hub', executor: 'Exec', advisor: 'Adv' }[id];
          const model = formatModel(m.model).replace(/^(DeepSeek|Gemini|Claude|Codex)[ -]+/i, '').replace(/-/g, ' ');
          const count = Number(n?.concurrent) || 0;
          const lines = activityLines(n || { id }, lang);
          const effort = id === 'executor' ? lines.shift() : '';
          const modelLine = (model || t('unknown')) + (effort ? ' · ' + effort : '');
          const status = n?.active_conversation_count === null ? t('unknown')
            : n?.active ? t('statusInProgress') : (lang === 'zh' ? '空闲' : 'Idle');
          const full = effort ? [code + ' ' + m.provider, modelLine, ...lines].join(' · ')
            : [m.name, m.role_zh, lang === 'en' && m.role_en, m.provider, m.model || t('unknown'),
            status, ...(lines.length ? lines : [(lang === 'zh' ? '并发 ' : 'Concurrent ') + count])].filter(Boolean).join(' · ');
          b.title = full;
          b.setAttribute('aria-label', full);
          const nextHtml = `<strong><span>${code}</span> ${esc(m.provider)}</strong><small>${esc(modelLine)}${!lines.length && count ? ' · ' + count : ''}${n?.active ? '<i></i>' : ''}</small>`
            + lines.map(line => `<small>${esc(line)}</small>`).join('');
          if (nextHtml !== lastButtonHtml[id]) {
            b.innerHTML = nextHtml;
            lastButtonHtml[id] = nextHtml;
            labelsChanged = true;
          }
        }
        if (labelsChanged) measureNodeSizes();
        renderDetail();
        invalidate();
      }

      $('.orbit-close').onclick = () => {
        selected = null;
        card.hidden = true;
        renderDetail();
        invalidate();
      };

      card.addEventListener('click', e => {
        const btn = e.target.closest('[data-filter-role]');
        if (btn) window.dispatchEvent(new CustomEvent('tribody-filter-role', { detail: btn.dataset.filterRole }));
      });

      function resetView() {
        labelLayout.clear();
        ({ yaw, pitch, zoom } = defaultView);
        panX = 0; panY = 0; velocity = 0; tiltVelocity = 0;
        invalidate();
      }

      $('.orbit-tools').onclick = e => {
        const act = e.target.closest('button')?.dataset.action;
        if (!act) return;
        if (act === 'reset') resetView();
        if (act === 'in') { zoom = Math.min(2.4, zoom + 0.14); invalidate(); }
        if (act === 'out') { zoom = Math.max(0.6, zoom - 0.14); invalidate(); }
        if (act === 'pause') { paused = !paused; renderLabels(); }
      };

      // Interactive pointer orbit & wheel zoom
      stage.onpointerdown = e => {
        if (e.button !== 0 || e.target.closest('.orbit-tools') || e.target.closest('.orbit-nodes button')) return;
        velocity = 0; tiltVelocity = 0; suppressClick = false;
        drag = { id: e.pointerId, x: e.clientX, y: e.clientY, sx: e.clientX, sy: e.clientY, t: e.timeStamp };
        stage.setPointerCapture(e.pointerId);
      };
      stage.onpointermove = e => {
        if (!drag || e.pointerId !== drag.id) return;
        const dx = e.clientX - drag.x;
        const dy = e.clientY - drag.y;
        if (Math.hypot(e.clientX - drag.sx, e.clientY - drag.sy) > 4) suppressClick = true;
        const dt = Math.max(8, e.timeStamp - drag.t);
        yaw -= dx / 180;
        pitch = Math.max(-0.85, Math.min(0.85, pitch - dy / 180));
        velocity = (-dx / 180) / dt;
        tiltVelocity = (-dy / 180) / dt;
        drag.x = e.clientX; drag.y = e.clientY; drag.t = e.timeStamp;
        invalidate();
      };
      const endDrag = e => {
        if (!drag || e.pointerId !== drag.id) return;
        if (stage.hasPointerCapture(drag.id)) stage.releasePointerCapture(drag.id);
        drag = null;
      };
      stage.onpointerup = endDrag;
      stage.onpointercancel = endDrag;
      stage.addEventListener('wheel', e => {
        if (!e.ctrlKey && !e.metaKey) return;
        e.preventDefault();
        zoom = Math.max(0.6, Math.min(2.4, zoom * Math.exp(-e.deltaY * 0.002)));
        invalidate();
      }, { passive: false });
      stage.addEventListener('dblclick', e => {
        if (!e.target.closest('.orbit-tools')) resetView();
      });

      function hasActivity() {
        if (state?.is_demo) return true;
        if (state?.nodes?.some(n => n.active)) return true;
        if (state?.links?.some(l => l.active)) return true;
        return false;
      }

      function isHiddenOrCollapsed() {
        return !root.isConnected || document.hidden || !isInView || stage.clientWidth === 0 || stage.clientHeight === 0;
      }

      function targetFrameMs() {
        if (drag || Math.abs(velocity) + Math.abs(tiltVelocity) > 0.00002) return 16;
        if (windowFocused) return 16;
        return hasActivity() ? 16 : 33;
      }

      function cancelScheduled() {
        if (frameId) {
          cancelAnimationFrame(frameId);
          frameId = 0;
        }
        if (timerId) {
          clearTimeout(timerId);
          timerId = 0;
        }
      }

      function scheduleNext(waitMs) {
        cancelScheduled();
        if (isHiddenOrCollapsed()) {
          previous = 0;
          return;
        }
        if (waitMs <= 20) {
          frameId = requestAnimationFrame(tick);
        } else {
          timerId = setTimeout(() => {
            timerId = 0;
            if (!isHiddenOrCollapsed()) {
              frameId = requestAnimationFrame(tick);
            } else {
              previous = 0;
            }
          }, waitMs);
        }
      }

      function invalidate() {
        dirty = true;
        if (isHiddenOrCollapsed()) {
          cancelScheduled();
          return;
        }
        if (!frameId) {
          if (timerId) {
            clearTimeout(timerId);
            timerId = 0;
          }
          frameId = requestAnimationFrame(tick);
        }
      }

      function tick(now) {
        frameId = 0;
        if (isHiddenOrCollapsed()) {
          previous = 0;
          return;
        }
        const rawDt = previous ? Math.max(0, now - previous) : 16;
        const targetMs = targetFrameMs();
        if (!dirty && previous && rawDt < targetMs - 2) {
          scheduleNext(targetMs - rawDt);
          return;
        }
        previous = now;
        const inertiaDt = Math.min(rawDt, 40);
        const clockDt = Math.min(rawDt, 1200);
        if (!drag && (Math.abs(velocity) + Math.abs(tiltVelocity) > 0.00002)) {
          const decay = Math.exp(-inertiaDt / 180);
          yaw += velocity * inertiaDt * 0.7;
          pitch = Math.max(-0.85, Math.min(0.85, pitch + tiltVelocity * inertiaDt * 0.7));
          velocity *= decay;
          tiltVelocity *= decay;
          dirty = true;
        }
        if (!paused) {
          clock += clockDt;
          dirty = true;
        }
        if (dirty) {
          draw(now);
          dirty = false;
        }
        if (!paused || drag || Math.abs(velocity) + Math.abs(tiltVelocity) > 0.00002) {
          scheduleNext(targetFrameMs());
        }
      }

      const ro = new ResizeObserver(() => {
        measureNodeSizes();
        if (isHiddenOrCollapsed()) {
          cancelScheduled();
        } else {
          invalidate();
        }
      });
      ro.observe(stage);

      if (typeof IntersectionObserver !== 'undefined') {
        const io = new IntersectionObserver(entries => {
          isInView = entries.some(e => e.isIntersecting);
          if (isInView) {
            invalidate();
          } else {
            cancelScheduled();
            previous = 0;
          }
        }, { threshold: 0.01 });
        io.observe(stage);
      }

      const mo = new MutationObserver(() => invalidate());
      mo.observe(document.documentElement, { attributes: true, attributeFilter: ['data-theme'] });
      window.addEventListener('tribody-lang', renderLabels);

      window.addEventListener('focus', () => {
        windowFocused = true;
        invalidate();
      });
      window.addEventListener('blur', () => {
        windowFocused = false;
      });
      document.addEventListener('visibilitychange', () => {
        if (document.hidden) {
          cancelScheduled();
          previous = 0;
        } else {
          invalidate();
        }
      });

      renderLabels();
      measureNodeSizes();
      invalidate();

      return {
        update(orbitState, snapshot) {
          if (!orbitState) return;
          state = { ...orbitState, nodes: (orbitState.nodes || []).map(n =>
            n.id === 'executor' ? executorNode(n, snapshot) : n) };
          offline = false;
          for (const node of orbitState.nodes || []) {
            if (models[node.id]) {
              models[node.id].name = node.name || models[node.id].name;
              models[node.id].provider = node.provider ?? models[node.id].provider;
              models[node.id].shared_with = node.shared_with || null;
              models[node.id].model = node.model || '';
              models[node.id].role_en = node.role_en || models[node.id].role_en;
              models[node.id].role_zh = node.role_zh || models[node.id].role_zh;
              models[node.id].color = node.color || models[node.id].color;
              models[node.id].accent = node.accent || models[node.id].accent;
            }
          }
          renderLabels();
        },
        offline() {
          offline = true;
          renderLabels();
        },
      };
    },
  };
})();
