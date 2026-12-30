"use client";

import { useEffect, useRef, useState } from "react";
import * as THREE from "three";
import { usePreferences } from "@/lib/preferences";

/**
 * The Jarvis mark: a faceted core inside two counter-rotating gimbal rings.
 * It speeds up while Jarvis is analysing, and stops when offscreen, when motion is paused,
 * or when the user prefers reduced motion. If WebGL is unavailable it shows a static SVG.
 */

interface ThreeLensMarkProps {
  size: number;
  active?: boolean;
  label?: string;
}

const PALETTE = {
  light: { core: "#1E3A5F", navy: "#1E3A5F", green: "#16A34A" },
  dark: { core: "#80A6FF", navy: "#6F8FE8", green: "#3FE0C5" },
} as const;

export function ThreeLensMark({ size, active = false, label = "Jarvis" }: ThreeLensMarkProps) {
  const hostRef = useRef<HTMLDivElement>(null);
  const [fallback, setFallback] = useState(false);
  const { theme, motionOn } = usePreferences();

  // Latest values read inside the animation loop without re-creating the renderer.
  const activeRef = useRef(active);
  const motionRef = useRef(motionOn);
  const themeRef = useRef(theme);
  const repaintRef = useRef<(() => void) | null>(null);

  useEffect(() => {
    activeRef.current = active;
  }, [active]);

  useEffect(() => {
    motionRef.current = motionOn;
    repaintRef.current?.();
  }, [motionOn]);

  useEffect(() => {
    themeRef.current = theme;
    repaintRef.current?.();
  }, [theme]);

  useEffect(() => {
    const host = hostRef.current;
    if (!host) return;

    let renderer: THREE.WebGLRenderer;
    try {
      renderer = new THREE.WebGLRenderer({ alpha: true, antialias: true, powerPreference: "low-power" });
    } catch {
      setFallback(true);
      return;
    }

    renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
    renderer.setSize(size, size);
    renderer.domElement.setAttribute("aria-hidden", "true");
    host.appendChild(renderer.domElement);

    const scene = new THREE.Scene();
    const camera = new THREE.PerspectiveCamera(36, 1, 0.1, 50);
    camera.position.z = 5.2;

    scene.add(new THREE.AmbientLight(0xffffff, 0.9));
    const key = new THREE.DirectionalLight(0xffffff, 1.2);
    key.position.set(3, 4, 5);
    scene.add(key);

    const coreMaterial = new THREE.MeshStandardMaterial({ color: PALETTE.light.core, flatShading: true, metalness: 0.25, roughness: 0.45 });
    const navyMaterial = new THREE.MeshStandardMaterial({ color: PALETTE.light.navy, metalness: 0.3, roughness: 0.4 });
    const greenMaterial = new THREE.MeshStandardMaterial({ color: PALETTE.light.green, metalness: 0.3, roughness: 0.4 });

    const core = new THREE.Mesh(new THREE.IcosahedronGeometry(0.95, 0), coreMaterial);
    const navyRing = new THREE.Mesh(new THREE.TorusGeometry(1.5, 0.04, 12, 96), navyMaterial);
    const greenRing = new THREE.Mesh(new THREE.TorusGeometry(1.78, 0.03, 12, 96), greenMaterial);
    greenRing.rotation.x = Math.PI / 2.6;
    scene.add(core, navyRing, greenRing);

    const applyPalette = () => {
      const colors = PALETTE[themeRef.current];
      coreMaterial.color.set(colors.core);
      navyMaterial.color.set(colors.navy);
      greenMaterial.color.set(colors.green);
    };

    let visible = true;
    let needsPaint = true;
    let frame = 0;
    let last = performance.now();

    const paint = () => {
      applyPalette();
      renderer.render(scene, camera);
      needsPaint = false;
    };
    repaintRef.current = () => {
      needsPaint = true;
    };

    const tick = (now: number) => {
      const dt = Math.min((now - last) / 1000, 0.05);
      last = now;
      const animate = motionRef.current && visible;

      if (animate) {
        const speed = activeRef.current ? 2.6 : 1;
        core.rotation.y += dt * 0.55 * speed;
        core.rotation.x += dt * 0.22 * speed;
        navyRing.rotation.z += dt * 0.7 * speed;
        navyRing.rotation.x += dt * 0.25 * speed;
        greenRing.rotation.z -= dt * 0.95 * speed;
        greenRing.rotation.y += dt * 0.3 * speed;
        needsPaint = true;
      }

      if (needsPaint) paint();
      frame = requestAnimationFrame(tick);
    };

    const observer = new IntersectionObserver(
      ([entry]) => {
        visible = entry.isIntersecting;
      },
      { threshold: 0.01 }
    );
    observer.observe(host);

    paint();
    frame = requestAnimationFrame(tick);

    return () => {
      cancelAnimationFrame(frame);
      observer.disconnect();
      repaintRef.current = null;
      scene.traverse((object) => {
        if (object instanceof THREE.Mesh) {
          object.geometry.dispose();
          const material = object.material;
          if (Array.isArray(material)) material.forEach((m) => m.dispose());
          else material.dispose();
        }
      });
      renderer.dispose();
      renderer.forceContextLoss();
      renderer.domElement.remove();
    };
  }, [size]);

  if (fallback) {
    return (
      <svg role="img" aria-label={label} width={size} height={size} viewBox="0 0 100 100" className="text-primary dark:text-secondary">
        <circle cx="50" cy="50" r="22" fill="currentColor" opacity="0.9" />
        <ellipse cx="50" cy="50" rx="36" ry="14" fill="none" stroke="currentColor" strokeWidth="3" />
        <ellipse cx="50" cy="50" rx="44" ry="18" fill="none" stroke="rgb(var(--accent))" strokeWidth="2.4" transform="rotate(-24 50 50)" />
      </svg>
    );
  }

  return <div ref={hostRef} role="img" aria-label={label} style={{ width: size, height: size }} className="shrink-0" />;
}
