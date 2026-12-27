import { useEffect, useRef } from 'react';

/**
 * A shallow material-point surface for the new-chat screen. Long travelling
 * waves carry staggered rows of particles; depth and edge fades keep the
 * composer dominant. Decorative only, with no pointer handling.
 */
const FPS = 30;
const SPACING = 8.5;

interface Particle {
  x0: number;
  depth: number;
  tracer: boolean;
  offset: number;
  size: number;
}

interface ParticleRow {
  depth: number;
  particles: Particle[];
}

interface Palette {
  ink: string;
  tracer: string;
  alpha: number;
  contourAlpha: number;
}

function readPalette(element: HTMLElement): Palette {
  const style = window.getComputedStyle(element);
  const dark = document.documentElement.classList.contains('dark');
  return {
    ink: style.getPropertyValue('--pc-ink').trim() || '#18181a',
    tracer: style.getPropertyValue('--color-ring-primary').trim() || '#2869d1',
    alpha: dark ? 0.29 : 0.24,
    contourAlpha: dark ? 0.09 : 0.065,
  };
}

function sample(index: number, salt: number) {
  const value = Math.sin(index * 127.1 + salt * 311.7) * 43758.5453;
  return value - Math.floor(value);
}

export function ParticleField({ className = '' }: { className?: string }) {
  const hostRef = useRef<HTMLDivElement>(null);
  const canvasRef = useRef<HTMLCanvasElement>(null);

  useEffect(() => {
    const host = hostRef.current;
    const canvas = canvasRef.current;
    const ctx = canvas?.getContext('2d');
    if (!host || !canvas || !ctx) return;

    const reduceMotion = window.matchMedia('(prefers-reduced-motion: reduce)');
    let palette = readPalette(host);
    let width = 0;
    let height = 0;
    let dpr = 1;
    let rows: ParticleRow[] = [];
    let frame = 0;
    let last = 0;
    let time = 0;

    // The same displacement is shared by contours and material points.
    // Amplitudes decay with depth, so the surface moves more than its base.
    const position = (x0: number, depth: number): [number, number] => {
      const longWave = (2 * Math.PI) / Math.max(560, width * 0.82);
      const shortWave = (2 * Math.PI) / Math.max(290, width * 0.38);
      const phase1 = x0 * longWave - time * 0.64;
      const phase2 = x0 * shortWave + time * 0.82 + 1.1;
      const amplitude1 = height * 0.1 * Math.exp(-longWave * depth * 1.3);
      const amplitude2 = height * 0.035 * Math.exp(-shortWave * depth * 1.3);
      const slosh =
        height *
        0.055 *
        Math.cos((x0 / Math.max(1, width)) * Math.PI) *
        Math.sin(time * 0.38 + 0.7) *
        Math.exp(-depth / height);
      return [
        x0 + amplitude1 * Math.cos(phase1) + amplitude2 * Math.cos(phase2),
        height * 0.34 +
          depth -
          amplitude1 * Math.sin(phase1) -
          amplitude2 * Math.sin(phase2) -
          slosh,
      ];
    };

    const draw = () => {
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      ctx.clearRect(0, 0, width, height);
      if (width <= 0 || height <= 0) return;

      // Three almost transparent contours expose the curved surface without
      // outlining every row of the particle lattice.
      ctx.strokeStyle = palette.ink;
      ctx.lineWidth = 0.6;
      for (const depth of [0, 18, 42]) {
        ctx.globalAlpha = palette.contourAlpha * Math.exp(-depth / 38);
        ctx.beginPath();
        for (let x0 = -32; x0 <= width + 32; x0 += 7) {
          const [x, y] = position(x0, depth);
          if (x0 === -32) ctx.moveTo(x, y);
          else ctx.lineTo(x, y);
        }
        ctx.stroke();
      }

      for (const row of rows) {
        const depthFade = Math.max(0, 1 - row.depth / (height * 0.77));
        const alpha = palette.alpha * Math.pow(depthFade, 1.5);
        for (const particle of row.particles) {
          const [x, y] = position(particle.x0, particle.depth);
          const bottomFade = Math.min(1, Math.max(0, (height - y) / (height * 0.2)));
          // A slow glint travels across the crest, rather than random flickering.
          const glint = 0.86 + 0.14 * Math.sin(particle.x0 / 130 - time * 0.6 + particle.offset);
          ctx.globalAlpha = alpha * bottomFade * glint;
          ctx.fillStyle = palette.ink;
          const size = particle.size;
          ctx.fillRect(x - size / 2, y - size / 2, size, size);
          if (particle.tracer) {
            ctx.globalAlpha = 0.48 * Math.sqrt(depthFade) * bottomFade;
            ctx.fillStyle = palette.tracer;
            ctx.fillRect(x - 0.95, y - 0.95, 1.9, 1.9);
          }
        }
      }
      ctx.globalAlpha = 1;
    };

    const resize = () => {
      const rect = host.getBoundingClientRect();
      dpr = Math.min(window.devicePixelRatio || 1, 2);
      width = rect.width;
      height = Math.round(Math.min(210, Math.max(115, rect.height * 0.22)));
      canvas.width = Math.max(1, Math.round(width * dpr));
      canvas.height = Math.max(1, Math.round(height * dpr));
      canvas.style.height = `${height}px`;
      rows = [];
      let rowIndex = 0;
      for (let depth = 0; depth < height * 0.78; depth += SPACING, rowIndex += 1) {
        const particles: Particle[] = [];
        const stagger = rowIndex % 2 ? SPACING / 2 : 0;
        let column = 0;
        for (let x = -40 + stagger; x < width + 40; x += SPACING, column += 1) {
          const id = rowIndex * 4096 + column;
          // Fixed subpixel offsets preserve the point-field character without
          // reshuffling the whole surface whenever a sidebar changes its size.
          particles.push({
            x0: x + (sample(id, 1) - 0.5) * 1.3,
            depth: depth + (sample(id, 2) - 0.5) * 0.65,
            tracer: rowIndex > 1 && sample(id, 3) < 0.005,
            offset: sample(id, 4) * Math.PI,
            size: rowIndex < 3 ? 1.35 : 0.85 + sample(id, 5) * 0.45,
          });
        }
        rows.push({ depth, particles });
      }
      draw();
    };

    const loop = (now: number) => {
      frame = requestAnimationFrame(loop);
      if (now - last < 1000 / FPS) return;
      time += Math.min(0.1, (now - last) / 1000 || 1 / FPS);
      last = now;
      draw();
    };

    const start = () => {
      cancelAnimationFrame(frame);
      if (reduceMotion.matches || document.hidden) {
        draw();
        return;
      }
      last = window.performance.now();
      frame = requestAnimationFrame(loop);
    };

    const themeObserver = new MutationObserver(() => {
      palette = readPalette(host);
      draw();
    });
    themeObserver.observe(document.documentElement, {
      attributes: true,
      attributeFilter: ['class', 'style', 'data-theme'],
    });

    const resizeObserver = new ResizeObserver(resize);
    resizeObserver.observe(host);
    resize();
    start();
    document.addEventListener('visibilitychange', start);
    reduceMotion.addEventListener('change', start);

    return () => {
      cancelAnimationFrame(frame);
      themeObserver.disconnect();
      resizeObserver.disconnect();
      document.removeEventListener('visibilitychange', start);
      reduceMotion.removeEventListener('change', start);
    };
  }, []);

  return (
    <div ref={hostRef} className={`pc-particle-field ${className}`} aria-hidden="true">
      <canvas ref={canvasRef} />
    </div>
  );
}
