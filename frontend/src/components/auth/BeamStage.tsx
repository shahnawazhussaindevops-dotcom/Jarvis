'use client';

import { useEffect, useRef, type RefObject } from 'react';
import { usePreferences } from '@/lib/preferences';

export type AuthPhase = 'idle' | 'auth' | 'done';

export interface BeamStageProps {
  /** idle: waiting for the user. auth: sign-in running. done: signed in. */
  phase: AuthPhase;
  /**
   * Index (0-2) of the step currently running while phase is "auth".
   * Each time it goes up, one pulse of light drops down the beam and rings the floor.
   */
  step?: number;
  /** The sign-in button. The success tick lands where this button sits. */
  anchorRef?: RefObject<HTMLElement | null>;
  className?: string;
}

const TAU = Math.PI * 2;
const clamp = (x: number, a: number, b: number) => (x < a ? a : x > b ? b : x);
const lerp = (a: number, b: number, x: number) => a + (b - a) * x;
const eio = (x: number) => {
  x = clamp(x, 0, 1);
  return x < 0.5 ? 4 * x * x * x : 1 - Math.pow(-2 * x + 2, 3) / 2;
};
const sm = (x: number) => {
  x = clamp(x, 0, 1);
  return x * x * (3 - 2 * x);
};

interface Engine {
  lastT: number | null;
  prevPhase: AuthPhase;
  prevStep: number;
  spread: number;
  power: number;
  mix: number;
  flare: number;
  chkT: number | null;
  chkA: number;
  pulses: number[]; // start times
  spawned: number;
}

export default function BeamStage({ phase, step = 0, anchorRef, className }: BeamStageProps) {
  const canvasRef = useRef<HTMLCanvasElement>(null);
  const live = useRef({ phase, step });
  const kickRef = useRef<(() => void) | null>(null);
  const { theme } = usePreferences();
  const lightRef = useRef(false);
  lightRef.current = theme === 'light';
  live.current = { phase, step };

  useEffect(() => {
    kickRef.current?.();
  }, [phase, step]);

  useEffect(() => {
    const canvas = canvasRef.current;
    if (!canvas) return;
    const ctx = canvas.getContext('2d');
    if (!ctx) return;
    const c: CanvasRenderingContext2D = ctx;

    const mq = window.matchMedia('(prefers-reduced-motion: reduce)');
    const e: Engine = {
      lastT: null,
      prevPhase: 'idle',
      prevStep: 0,
      spread: 1,
      power: 1,
      mix: 0,
      flare: 0,
      chkT: null,
      chkA: 0,
      pulses: [],
      spawned: 0,
    };
    const t0 = performance.now();
    let raf = 0;
    let size = { w: 0, h: 0, dpr: 1 };

    const resize = () => {
      const w = canvas.clientWidth;
      const h = canvas.clientHeight;
      const dpr = Math.min(window.devicePixelRatio || 1, 2);
      size = { w, h, dpr };
      canvas.width = Math.round(w * dpr);
      canvas.height = Math.round(h * dpr);
    };

    const frame = (now: number) => {
      raf = 0;
      const still = mq.matches;
      const t = still ? 2.4 : (now - t0) / 1000;
      const { phase: ph, step: sp } = live.current;
      const dt = e.lastT != null && !still ? clamp(t - e.lastT, 0, 0.1) : 0;
      e.lastT = t;

      // events
      if (ph !== e.prevPhase) {
        if (ph === 'auth') {
          e.spawned = 0;
          e.pulses = [];
        }
        if (ph === 'done') {
          e.chkT = t;
          if (!still && e.spawned < 3) {
            e.pulses.push(t);
            e.spawned++;
          }
        }
        if (ph === 'idle') {
          e.chkT = null;
          e.pulses = [];
          e.spawned = 0;
        }
        e.prevPhase = ph;
        e.prevStep = sp;
      } else if (ph === 'auth' && sp > e.prevStep) {
        if (!still) {
          for (let i = e.prevStep; i < Math.min(sp, 3); i++) {
            e.pulses.push(t + (i - e.prevStep) * 0.35);
            e.spawned++;
          }
        }
        e.prevStep = sp;
      }

      // beam shape: narrow and intense while signing in, wide and green once through
      const tgt =
        ph === 'idle'
          ? { spread: 1, power: 1, mix: 0, flare: 0 }
          : ph === 'auth'
            ? { spread: 0.42, power: 1.25, mix: 0, flare: 0 }
            : { spread: 1.75, power: 1.3, mix: 1, flare: 1 };
      const k = still ? 1 : 1 - Math.exp(-dt * (ph === 'done' ? 3.2 : 4));
      e.spread += (tgt.spread - e.spread) * k;
      e.power += (tgt.power - e.power) * k;
      e.mix += (tgt.mix - e.mix) * k;
      e.flare += (tgt.flare - e.flare) * k;
      e.chkA += ((ph === 'done' ? 1 : 0) - e.chkA) * (still ? 1 : 1 - Math.exp(-dt * (ph === 'done' ? 12 : 5)));
      const chk = e.chkT != null ? (still ? 1 : clamp((t - e.chkT - 0.1) / 0.4, 0, 1)) : e.chkA > 0.01 ? 1 : 0;

      let slotY = size.h * 0.5;
      const el = anchorRef?.current;
      if (el) {
        const br = el.getBoundingClientRect();
        const cr = canvas.getBoundingClientRect();
        slotY = br.top + br.height / 2 - cr.top;
      }

      draw(c, size.w, size.h, size.dpr, t, e, chk, slotY, lightRef.current);

      if (!still) raf = requestAnimationFrame(frame);
    };

    const kick = () => {
      if (!raf) raf = requestAnimationFrame(frame);
    };
    kickRef.current = kick;
    resize();
    const ro = new ResizeObserver(() => {
      resize();
      kick();
    });
    ro.observe(canvas);
    mq.addEventListener('change', kick);
    kick();

    return () => {
      if (raf) cancelAnimationFrame(raf);
      ro.disconnect();
      mq.removeEventListener('change', kick);
      kickRef.current = null;
    };
  }, [anchorRef]);

  return (
    <canvas
      ref={canvasRef}
      aria-hidden="true"
      className={className}
      style={{ position: 'absolute', inset: 0, width: '100%', height: '100%', display: 'block' }}
    />
  );
}

function draw(
  c: CanvasRenderingContext2D,
  w: number,
  h: number,
  dpr: number,
  t: number,
  e: Engine,
  chk: number,
  slotY: number,
  light: boolean,
) {
  if (!w || !h) return;
  c.setTransform(dpr, 0, 0, dpr, 0, 0);
  c.clearRect(0, 0, w, h);

  const cx = w / 2;
  const floor = Math.round(h * 0.76) + 0.5;
  const mix = e.mix;
  const flare = e.flare;
  const spread = e.spread * (1 + 0.05 * Math.sin(t * 0.45));
  const power = e.power * (0.95 + 0.05 * Math.sin(t * 0.8 + 1));
  const a = w * 0.012 * spread;
  const b = clamp(w * 0.13, 90, 230) * spread;
  const tint = light
    ? `${Math.round(lerp(37, 14, mix))},${Math.round(lerp(99, 140, mix))},${Math.round(lerp(235, 122, mix))}`
    : `${Math.round(lerp(128, 110, mix))},${Math.round(lerp(166, 240, mix))},${Math.round(lerp(255, 220, mix))}`;
  let g: CanvasGradient;

  // the beam: sheared shafts of light, added together
  c.save();
  c.globalCompositeOperation = light ? 'source-over' : 'lighter';
  const NR = 34;
  const wr = b * 0.24;
  for (let i = 0; i < NR; i++) {
    const q = ((i + 0.5) / NR) * 2 - 1;
    const xi = q * Math.pow(Math.abs(q), 0.6);
    const al =
      (light ? 0.13 : 0.085) *
      (1 - 0.7 * Math.pow(Math.abs(q), 1.5)) *
      (0.72 + 0.28 * Math.sin(t * (0.3 + 0.07 * (i % 7)) + i * 1.7)) *
      power;
    c.save();
    c.transform(1, 0, (xi * (b - a)) / floor, 1, cx + xi * a, 0);
    g = c.createLinearGradient(-wr, 0, wr, 0);
    g.addColorStop(0, `rgba(${tint},0)`);
    g.addColorStop(0.5, `rgba(${tint},${al})`);
    g.addColorStop(1, `rgba(${tint},0)`);
    c.fillStyle = g;
    c.fillRect(-wr, 0, wr * 2, floor);
    c.restore();
  }
  const core = a * 1.6 + 8;
  g = c.createLinearGradient(cx - core, 0, cx + core, 0);
  g.addColorStop(0, 'rgba(235,244,255,0)');
  g.addColorStop(0.5, `rgba(${light ? '30,58,120' : '235,244,255'},${0.2 * power * (1 - 0.5 * mix)})`);
  g.addColorStop(1, 'rgba(235,244,255,0)');
  c.fillStyle = g;
  c.fillRect(cx - core, 0, core * 2, floor);
  c.restore();

  // fade the beam along its length and stop it at the floor
  c.save();
  c.globalCompositeOperation = 'destination-in';
  g = c.createLinearGradient(0, 0, 0, h);
  const fy = floor / h;
  g.addColorStop(0, 'rgba(0,0,0,1)');
  g.addColorStop(fy * 0.22, 'rgba(0,0,0,0.7)');
  g.addColorStop(fy * 0.58, 'rgba(0,0,0,0.44)');
  g.addColorStop(fy, 'rgba(0,0,0,0.9)');
  g.addColorStop(Math.min(1, fy + 0.001), 'rgba(0,0,0,0)');
  g.addColorStop(1, 'rgba(0,0,0,0)');
  c.fillStyle = g;
  c.fillRect(0, 0, w, h);
  c.restore();

  c.save();
  c.globalCompositeOperation = light ? 'source-over' : 'lighter';
  const ell = (ex: number, ey: number, rx: number, ry: number, col0: string, col1: string) => {
    c.save();
    c.translate(ex, ey);
    c.scale(rx, ry);
    const eg = c.createRadialGradient(0, 0, 0, 0, 0, 1);
    eg.addColorStop(0, col0);
    eg.addColorStop(1, col1);
    c.fillStyle = eg;
    c.fillRect(-1, -1, 2, 2);
    c.restore();
  };
  // pool of light on the floor, its reflection and the horizon
  ell(cx, floor, b * (1.9 + 1.2 * flare), Math.max(10, h * 0.03), `rgba(${tint},${0.75 * power})`, `rgba(${tint},0)`);
  ell(cx, floor, b * 0.9, Math.max(5, h * 0.012), `rgba(${light ? '37,99,235' : '255,255,255'},${0.7 * power})`, light ? 'rgba(37,99,235,0)' : 'rgba(255,255,255,0)');
  c.save();
  c.beginPath();
  c.rect(0, floor, w, h - floor);
  c.clip();
  ell(cx, floor, b * 1.5, h * 0.2, `rgba(${tint},${0.2 * power})`, `rgba(${tint},0)`);
  c.restore();
  const hw = w * lerp(0.36, 0.5, flare);
  g = c.createLinearGradient(cx - hw, 0, cx + hw, 0);
  g.addColorStop(0, `rgba(${tint},0)`);
  g.addColorStop(0.5, `rgba(${tint},${lerp(0.5, 0.95, flare)})`);
  g.addColorStop(1, `rgba(${tint},0)`);
  c.strokeStyle = g;
  c.lineWidth = 1;
  c.beginPath();
  c.moveTo(cx - hw, floor);
  c.lineTo(cx + hw, floor);
  c.stroke();

  // dust rising through the light
  for (let i = 0; i < 120; i++) {
    const lane = (((i * 0.618034) % 1) * 2 - 1) * 1.25;
    const rise = 7 + ((i * 0.37) % 1) * 15;
    const up = (t * rise + ((i * 0.754877) % 1) * floor) % floor;
    const y = floor - up;
    const x = cx + lane * lerp(a, b, y / floor) + Math.sin(t * 0.4 + i) * 6;
    const br = Math.exp(-lane * lane * 1.7) * (0.45 + 0.55 * Math.sin(t * 1.3 + i * 2.1)) * sm(up / 40) * sm(y / 80);
    if (br < 0.03) continue;
    c.fillStyle = light ? `rgba(30,58,120,${0.6 * br * power})` : `rgba(225,238,255,${0.85 * br * power})`;
    c.beginPath();
    c.arc(x, y, 0.8 + ((i * 0.33) % 1) * 1.3, 0, TAU);
    c.fill();
  }

  // one pulse of light per finished step: it falls, then rings the floor
  const FALL = 0.645;
  for (const p0 of e.pulses) {
    const lt = t - p0;
    if (lt < 0 || lt > FALL + 0.7) continue;
    if (lt < FALL) {
      const fall = lt / FALL;
      const y = lerp(-30, floor, fall * fall);
      const len = 60 + 120 * fall;
      g = c.createLinearGradient(0, y - len, 0, y);
      g.addColorStop(0, (light ? 'rgba(14,140,122,0)' : 'rgba(95,240,214,0)'));
      g.addColorStop(1, (light ? 'rgba(14,140,122,0.95)' : 'rgba(190,255,242,0.95)'));
      c.strokeStyle = g;
      c.lineWidth = 2.5;
      c.lineCap = 'round';
      c.beginPath();
      c.moveTo(cx, y - len);
      c.lineTo(cx, y);
      c.stroke();
      ell(cx, y, 26, 26, light ? 'rgba(14,140,122,0.7)' : 'rgba(120,245,225,0.7)', light ? 'rgba(14,140,122,0)' : 'rgba(120,245,225,0)');
    } else {
      const rp = clamp((lt - FALL) / 0.7, 0, 1);
      const rx = b * (0.15 + 2.3 * sm(rp));
      c.strokeStyle = `rgba(${light ? '14,140,122' : '95,240,214'},${0.9 * (1 - rp)})`;
      c.lineWidth = 1.5;
      c.beginPath();
      c.ellipse(cx, floor, rx, rx * 0.11, 0, 0, TAU);
      c.stroke();
      ell(cx, floor, b * 1.2, h * 0.05, `rgba(${light ? '14,140,122' : '120,245,225'},${0.55 * (1 - rp)})`, light ? 'rgba(14,140,122,0)' : 'rgba(120,245,225,0)');
    }
  }
  c.restore();

  // the tick lands where the button was
  if (chk > 0 && e.chkA > 0.01) {
    const sz = 40;
    const A = [cx - 0.48 * sz, slotY + 0.02 * sz];
    const B = [cx - 0.14 * sz, slotY + 0.36 * sz];
    const C = [cx + 0.52 * sz, slotY - 0.34 * sz];
    const l1 = Math.hypot(B[0] - A[0], B[1] - A[1]);
    const l2 = Math.hypot(C[0] - B[0], C[1] - B[1]);
    const d = eio(chk) * (l1 + l2);
    c.save();
    c.globalAlpha = e.chkA;
    c.shadowColor = light ? 'rgba(14,140,122,0.35)' : 'rgba(63,224,197,0.95)';
    c.shadowBlur = 20;
    c.lineWidth = 3.2;
    c.lineCap = 'round';
    c.lineJoin = 'round';
    c.strokeStyle = light ? '#0B8A7A' : '#B4FFF0';
    c.beginPath();
    c.moveTo(A[0], A[1]);
    if (d <= l1) {
      c.lineTo(lerp(A[0], B[0], d / l1), lerp(A[1], B[1], d / l1));
    } else {
      c.lineTo(B[0], B[1]);
      c.lineTo(lerp(B[0], C[0], (d - l1) / l2), lerp(B[1], C[1], (d - l1) / l2));
    }
    c.stroke();
    c.restore();
  }
}
