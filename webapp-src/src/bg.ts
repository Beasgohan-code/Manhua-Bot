/** Animated WebGL backdrop: aurora shader, drifting particles and slow
 *  wireframe orbs. three is external (CDN via importmap) so the page bundle
 *  stays small and three itself is browser-cached between visits. */

import * as THREE from 'three';

const VERT = 'varying vec2 v_uv; void main(){ v_uv = uv; gl_Position = projectionMatrix * modelViewMatrix * vec4(position, 1.0); }';

const FRAG = [
  'varying vec2 v_uv; uniform float u_time; uniform vec2 u_res; uniform vec2 u_ptr; uniform float u_sat;',
  'float hash(vec2 p){ return fract(sin(dot(p, vec2(127.1, 311.7))) * 43758.5453); }',
  'float noise(vec2 p){ vec2 i = floor(p), f = fract(p); f = f * f * (3.0 - 2.0 * f);',
  '  return mix(mix(hash(i), hash(i + vec2(1, 0)), f.x), mix(hash(i + vec2(0, 1)), hash(i + vec2(1, 1)), f.x), f.y); }',
  'float fbm(vec2 p){ float v = 0.0, a = 0.55; for(int i = 0; i < 5; i++){ v += a * noise(p); p = p * 2.03 + vec2(11.3, 7.7); a *= 0.5; } return v; }',
  'void main(){',
  '  vec2 uv = v_uv; uv.x *= u_res.x / u_res.y;',
  '  float t = u_time * 0.045;',
  '  vec2 p = uv * 2.6 + u_ptr * 0.35;',
  '  float n1 = fbm(p + vec2(t, -t * 0.7));',
  '  float n2 = fbm(p * 1.8 - vec2(t * 1.3, t * 0.5) + n1);',
  '  vec3 deep = vec3(0.014, 0.016, 0.045);',
  '  vec3 indigo = vec3(0.09, 0.08, 0.28);',
  '  vec3 violet = vec3(0.24, 0.11, 0.50);',
  '  vec3 cyan = vec3(0.05, 0.42, 0.52);',
  '  vec3 col = deep;',
  '  col = mix(col, indigo, smoothstep(0.3, 0.9, n1) * 0.9);',
  '  col = mix(col, violet, smoothstep(0.6, 1.1, n1 * 0.7 + n2 * 0.55) * 0.8);',
  '  col = mix(col, cyan, smoothstep(0.8, 1.3, n2) * 0.45);',
  '  float glow = pow(max(0.0, 1.0 - length(v_uv - 0.5 - u_ptr * 0.18) * 1.6), 2.0);',
  '  col += vec3(0.11, 0.08, 0.22) * glow;',
  '  float d = distance(v_uv, vec2(0.5));',
  '  col *= 1.0 - 0.65 * smoothstep(0.4, 0.95, d);',
  '  float lum = dot(col, vec3(0.299, 0.587, 0.114));',
  '  col = mix(vec3(lum), col, u_sat);',
  '  gl_FragColor = vec4(col, 1.0);',
  '}',
].join('\n');

const PARTICLES = 150;

function softSprite(canvas: HTMLCanvasElement): THREE.CanvasTexture {
  canvas.width = 64;
  canvas.height = 64;
  const ctx = canvas.getContext('2d');
  if (ctx) {
    const grad = ctx.createRadialGradient(32, 32, 0, 32, 32, 32);
    grad.addColorStop(0, 'rgba(255,255,255,1)');
    grad.addColorStop(0.35, 'rgba(199,210,254,0.85)');
    grad.addColorStop(1, 'rgba(165,180,252,0)');
    ctx.fillStyle = grad;
    ctx.fillRect(0, 0, 64, 64);
  }
  return new THREE.CanvasTexture(canvas);
}

export function initBackground(canvas: HTMLCanvasElement): void {
  const renderer = new THREE.WebGLRenderer({ canvas, antialias: false, alpha: true, powerPreference: 'low-power' });
  const reduceMotion = window.matchMedia('(prefers-reduced-motion: reduce)').matches;
  renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 1.75));

  const scene = new THREE.Scene();
  const camera = new THREE.PerspectiveCamera(55, 1, 0.1, 100);
  camera.position.set(0, 0, 6);

  const uniforms = {
    u_time: { value: 0 },
    u_res: { value: new THREE.Vector2(1, 1) },
    u_ptr: { value: new THREE.Vector2(0, 0) },
    u_sat: { value: 1 },
  };
  // Accent themes can grey the aurora out (mono = black & white, slate = muted).
  const satWin = window as unknown as { __mhBgSat?: (v: number) => void };
  satWin.__mhBgSat = (v: number): void => {
    uniforms.u_sat.value = v;
  };
  const curAccent = document.documentElement.dataset.accent || 'violet';
  uniforms.u_sat.value = curAccent === 'mono' ? 0 : curAccent === 'slate' ? 0.22 : 1;
  const aurora = new THREE.Mesh(
    new THREE.PlaneGeometry(22, 13),
    new THREE.ShaderMaterial({ uniforms, vertexShader: VERT, fragmentShader: FRAG }),
  );
  scene.add(aurora);

  // Drifting star dust.
  const pos = new Float32Array(PARTICLES * 3);
  const seeds = new Float32Array(PARTICLES);
  for (let i = 0; i < PARTICLES; i++) {
    pos[i * 3] = (Math.random() - 0.5) * 22;
    pos[i * 3 + 1] = (Math.random() - 0.5) * 13;
    pos[i * 3 + 2] = -2 + Math.random() * 4;
    seeds[i] = Math.random() * 100;
  }
  const pgeo = new THREE.BufferGeometry();
  pgeo.setAttribute('position', new THREE.BufferAttribute(pos, 3));
  const points = new THREE.Points(
    pgeo,
    new THREE.PointsMaterial({
      size: 0.055,
      map: softSprite(document.createElement('canvas')),
      transparent: true,
      depthWrite: false,
      blending: THREE.AdditiveBlending,
      opacity: 0.45,
      color: 0xc7d2fe,
    }),
  );
  scene.add(points);

  // Slow wireframe orbs floating in the deep background.
  const orbs: THREE.Mesh[] = [];
  const orbSpots: Array<[number, number, number, number]> = [
    [-4.4, 1.7, -1.6, 0.85],
    [4.8, -1.3, -2.2, 1.1],
    [3.6, 2.4, -3.2, 0.6],
    [-3.4, -2.4, -2.8, 0.7],
  ];
  for (const [x, y, z, s] of orbSpots) {
    const orb = new THREE.Mesh(
      new THREE.IcosahedronGeometry(s, 1),
      new THREE.MeshBasicMaterial({
        wireframe: true,
        transparent: true,
        opacity: 0.14,
        color: 0xa5b4fc,
        blending: THREE.AdditiveBlending,
        depthWrite: false,
      }),
    );
    orb.position.set(x, y, z);
    orbs.push(orb);
    scene.add(orb);
  }

  function resize(): void {
    const w = window.innerWidth;
    const h = window.innerHeight;
    renderer.setSize(w, h, false);
    camera.aspect = w / h;
    camera.updateProjectionMatrix();
    uniforms.u_res.value.set(w, h);
  }
  window.addEventListener('resize', resize);
  resize();

  const pointer = { x: 0, y: 0 };
  window.addEventListener('pointermove', (e: PointerEvent) => {
    pointer.x = (e.clientX / window.innerWidth - 0.5) * 2;
    pointer.y = (e.clientY / window.innerHeight - 0.5) * 2;
  }, { passive: true });

  const clock = new THREE.Clock();
  let raf = 0;

  function frame(): void {
    const t = clock.getElapsedTime();
    uniforms.u_time.value = reduceMotion ? 12.0 : t;
    uniforms.u_ptr.value.x += (pointer.x - uniforms.u_ptr.value.x) * 0.04;
    uniforms.u_ptr.value.y += (pointer.y - uniforms.u_ptr.value.y) * 0.04;

    // Scroll parallax: the backdrop drifts up slower than the page.
    const scrollY = window.scrollY || 0;
    camera.position.y += (-scrollY * 0.0016 - camera.position.y) * 0.06;
    camera.position.x += (uniforms.u_ptr.value.x * 0.35 - camera.position.x) * 0.04;
    camera.lookAt(0, camera.position.y, 0);

    points.rotation.z = t * 0.008;
    points.position.y = Math.sin(t * 0.07) * 0.25;
    for (let i = 0; i < PARTICLES; i++) {
      pos[i * 3 + 1] += Math.sin(t * 0.25 + seeds[i]) * 0.0009;
    }
    const attr = pgeo.getAttribute('position') as THREE.BufferAttribute;
    attr.needsUpdate = true;

    orbs.forEach((orb, i) => {
      orb.rotation.x = t * (0.05 + i * 0.013);
      orb.rotation.y = t * (0.07 + i * 0.017);
      orb.position.y += Math.sin(t * 0.3 + i * 2.1) * 0.0007;
    });

    renderer.render(scene, camera);
    if (!reduceMotion && !document.hidden) {
      raf = requestAnimationFrame(frame);
    }
  }

  cancelAnimationFrame(raf);
  frame();
  document.addEventListener('visibilitychange', () => {
    if (!document.hidden && !reduceMotion) {
      clock.getDelta();
      raf = requestAnimationFrame(frame);
    }
  });
}
