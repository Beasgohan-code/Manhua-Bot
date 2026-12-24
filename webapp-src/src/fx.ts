/** Animation helpers: anime.js for motion, mo.js for particle bursts. */

import anime from 'animejs';
import mojs from '@mojs/core';

const BURST_COLORS = ['#a855f7', '#22d3ee', '#f59e0b', '#ffffff', '#818cf8'];

/** Fade + rise a set of list items with a stagger (search results, rows). */
export function staggerIn(targets: string): void {
  try {
    anime({
      targets,
      opacity: [0, 1],
      translateY: [18, 0],
      duration: 560,
      delay: anime.stagger(45),
      easing: 'easeOutExpo',
    });
  } catch {
    /* decorative only */
  }
}

/** A little pop for buttons that just succeeded. */
export function pop(el: HTMLElement | null): void {
  if (!el) return;
  try {
    anime({ targets: el, scale: [1, 1.12, 1], duration: 420, easing: 'easeOutBack(2)' });
  } catch {
    /* decorative only */
  }
}

/** Gently pulse an element while something loads; returns a stop function. */
export function pulse(el: HTMLElement | null): () => void {
  if (!el) return () => undefined;
  try {
    const anim = anime({
      targets: el,
      scale: [1, 1.06],
      opacity: [1, 0.82],
      duration: 620,
      direction: 'alternate',
      loop: true,
      easing: 'easeInOutSine',
    });
    return () => {
      try {
        anim.pause();
        anime.remove(el);
        el.style.transform = '';
        el.style.opacity = '';
      } catch {
        /* already gone */
      }
    };
  } catch {
    return () => undefined;
  }
}

/** Count an element's number up to `value` (health dashboard tiles). */
export function countUp(el: HTMLElement, value: number): void {
  const state = { v: 0 };
  try {
    anime({
      targets: state,
      v: value,
      duration: 900,
      easing: 'easeOutExpo',
      round: 1,
      update: () => {
        el.textContent = String(Math.round(state.v));
      },
    });
  } catch {
    el.textContent = String(value);
  }
}

/** Particle burst + shockwave ring at viewport coordinates (mo.js). */
export function burstAt(clientX: number, clientY: number, big = false): void {
  const x = clientX + window.scrollX;
  const y = clientY + window.scrollY;
  try {
    const burst = new mojs.Burst({
      left: 0,
      top: 0,
      count: big ? 26 : 14,
      radius: { 0: big ? 95 : 55 },
      angle: { 0: 360 },
      children: {
        shape: ['circle', 'star'],
        fill: BURST_COLORS,
        radius: { 0: big ? 7 : 5 },
        duration: { 620: 980 },
        easing: 'cubic.out',
      },
      duration: 980,
      onComplete(): void {
        burst.el?.remove();
      },
    });
    burst.tune({ x, y }).replay(0, true);
    window.setTimeout(() => {
      try {
        burst.el?.remove();
      } catch {
        /* already removed */
      }
    }, 1500);

    const ring = new mojs.Shape({
      left: 0,
      top: 0,
      shape: 'circle',
      fill: 'none',
      stroke: '#a5b4fc',
      strokeWidth: { 5: 0 },
      radius: { 4: big ? 48 : 30 },
      duration: 620,
      easing: 'cubic.out',
      onComplete(): void {
        ring.el?.remove();
      },
    });
    ring.tune({ x, y }).replay(0, true);
    window.setTimeout(() => {
      try {
        ring.el?.remove();
      } catch {
        /* already removed */
      }
    }, 1000);
  } catch {
    /* decorative only */
  }
}

/** Burst from a click event (or the element center when no event is given). */
export function burstFrom(target: HTMLElement | null, ev?: MouseEvent, big = false): void {
  if (ev && typeof ev.clientX === 'number') {
    burstAt(ev.clientX, ev.clientY, big);
    return;
  }
  if (!target) return;
  const r = target.getBoundingClientRect();
  burstAt(r.left + r.width / 2, r.top + r.height / 2, big);
}
