/** Animation helpers: anime.js for motion, mo.js for particle bursts. */

import anime from 'animejs';
import mojs from '@mojs/core';

const BURST_COLORS = ['#a855f7', '#22d3ee', '#f59e0b', '#ffffff', '#818cf8'];

/** Respect the OS reduced-motion setting: motion helpers become instant. */
const REDUCED =
  typeof window !== 'undefined' && window.matchMedia('(prefers-reduced-motion: reduce)').matches;

/** Fade + rise a set of list items with a stagger (search results, rows). */
export function staggerIn(targets: string): void {
  if (REDUCED) return;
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
  if (REDUCED) {
    el.textContent = String(value);
    return;
  }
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

/** Sliding active-pill for the floating bottom nav. */
export function movePill(pill: HTMLElement, btn: HTMLElement | null, animate = true): void {
  if (!btn) return;
  const nav = pill.parentElement;
  if (!nav) return;
  const nr = nav.getBoundingClientRect();
  const br = btn.getBoundingClientRect();
  const x = br.left - nr.left + nav.scrollLeft;
  const w = br.width;
  const cur = { x: parseFloat(pill.dataset.x || '0'), w: parseFloat(pill.dataset.w || '0') };
  const apply = (cx: number, cw: number): void => {
    pill.style.transform = `translateX(${cx}px)`;
    pill.style.width = `${cw}px`;
    pill.dataset.x = String(cx);
    pill.dataset.w = String(cw);
  };
  pill.classList.add('ready');
  if (!animate || !cur.w) {
    apply(x, w);
    return;
  }
  const state = { x: cur.x, w: cur.w };
  try {
    anime({
      targets: state,
      x,
      w,
      duration: 440,
      easing: 'easeOutExpo',
      update: () => apply(state.x, state.w),
    });
  } catch {
    apply(x, w);
  }
}

/** Directional entrance for a view section (slides with the nav order). */
export function viewIn(section: HTMLElement, dir: number): void {
  if (REDUCED) return;
  try {
    anime({
      targets: section,
      opacity: [0, 1],
      translateX: [dir * 26, 0],
      translateY: [8, 0],
      duration: 380,
      easing: 'easeOutExpo',
      complete: () => {
        section.style.transform = '';
        section.style.opacity = '';
      },
    });
  } catch {
    /* section is already visible; animation is decorative */
  }
}

const revealObservers = new Map<string, IntersectionObserver>();

/** Reveal long-list items as they scroll into view (one observer per list). */
export function revealIn(itemSel: string, key: string): void {
  if (REDUCED) return;
  const items = Array.from(document.querySelectorAll<HTMLElement>(itemSel));
  if (!items.length) return;
  revealObservers.get(key)?.disconnect();
  revealObservers.delete(key);
  if (!('IntersectionObserver' in window)) {
    staggerIn(itemSel);
    return;
  }
  items.forEach((n) => {
    n.style.opacity = '0';
    n.style.transform = 'translateY(16px)';
  });
  const io = new IntersectionObserver(
    (entries) => {
      entries.forEach((en) => {
        if (!en.isIntersecting) return;
        const n = en.target as HTMLElement;
        io.unobserve(n);
        try {
          anime({
            targets: n,
            opacity: [0, 1],
            translateY: [16, 0],
            duration: 480,
            easing: 'easeOutExpo',
            complete: () => {
              n.style.opacity = '';
              n.style.transform = '';
            },
          });
        } catch {
          n.style.opacity = '';
          n.style.transform = '';
        }
      });
    },
    { threshold: 0.08 },
  );
  revealObservers.set(key, io);
  items.forEach((n) => io.observe(n));
}

/** Subtle 3D tilt that follows the pointer over cards (hover devices only). */
export function tiltCards(sel: string): void {
  if (REDUCED) return;
  if (!window.matchMedia('(hover: hover) and (pointer: fine)').matches) return;
  document.querySelectorAll<HTMLElement>(sel).forEach((card) => {
    if (card.dataset.tilt) return;
    card.dataset.tilt = '1';
    card.addEventListener('pointermove', (e: PointerEvent) => {
      const r = card.getBoundingClientRect();
      const px = (e.clientX - r.left) / r.width - 0.5;
      const py = (e.clientY - r.top) / r.height - 0.5;
      card.style.transform =
        `perspective(700px) rotateX(${(-py * 7).toFixed(2)}deg) rotateY(${(px * 9).toFixed(2)}deg) translateY(-4px)`;
    });
    card.addEventListener('pointerleave', () => {
      card.style.transform = '';
    });
  });
}
