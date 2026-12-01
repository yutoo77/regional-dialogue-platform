import { useEffect, useRef } from 'react';
import * as THREE from 'three';
import { mouthFrame, type PlaybackRef } from './playback';
import { avatarActivity, avatarPose, type AvatarPhase, type Presentation } from './presentation';

/** Procedural original guide bird. No downloaded model, texture, or VRM assets. */
export default function GuideScene({ phase, immersive = false, playbackRef, presentation, onUnavailable }: { phase: AvatarPhase; immersive?: boolean; playbackRef?: PlaybackRef; presentation?: Presentation; onUnavailable: () => void }) {
  const hostRef = useRef<HTMLDivElement>(null);
  const phaseRef = useRef({ phase, since: performance.now() });
  if (avatarActivity(phaseRef.current.phase) !== avatarActivity(phase)) {
    phaseRef.current.since = performance.now();
  }
  phaseRef.current.phase = phase;
  const presentationRef = useRef(presentation);
  presentationRef.current=presentation;
  const renderRef = useRef<(() => void) | null>(null);
  const unavailableRef = useRef(onUnavailable);
  unavailableRef.current = onUnavailable;

  useEffect(() => {
    const host = hostRef.current;
    if (!host) return;
    let renderer: THREE.WebGLRenderer;
    try {
      renderer = new THREE.WebGLRenderer({ antialias: true, alpha: true, powerPreference: 'low-power' });
    } catch {
      unavailableRef.current();
      return;
    }
    let disposed = false, failed = false;
    let frame = 0;
    let lastTime = 0;
    const startTime = performance.now();
    const motion = window.matchMedia('(prefers-reduced-motion: reduce)');
    const geometries = new Set<THREE.BufferGeometry>();
    const materials = new Set<THREE.Material>();
    const scene = new THREE.Scene();
    const camera = new THREE.OrthographicCamera(-2.7, 2.7, 2.2, -2.2, 0.1, 40);
    camera.position.set(0, 0.3, 8);
    camera.lookAt(0, 0.05, 0);
    renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, window.innerWidth <= 700 ? 1 : 1.5));
    renderer.setClearColor(0x000000, 0);
    renderer.outputColorSpace = THREE.SRGBColorSpace;
    renderer.domElement.setAttribute('aria-hidden', 'true');
    renderer.domElement.dataset.avatarCanvas = 'guide';
    host.appendChild(renderer.domElement);

    const group = new THREE.Group();
    scene.add(group);
    scene.add(new THREE.HemisphereLight(0xffffff, 0xb1bac6, 1.85));
    const sun = new THREE.DirectionalLight(0xffffff, 1.7);
    sun.position.set(-3, 5, 4);
    scene.add(sun);
    const fill = new THREE.DirectionalLight(0xffffff, .6);
    fill.position.set(4, 1, -2);
    scene.add(fill);

    const material = (color: number, roughness = 0.85) => {
      const value = new THREE.MeshStandardMaterial({ color, roughness });
      materials.add(value);
      return value;
    };
    const blue = material(0x6585bc);
    const darkBlue = material(0x385b94);
    const cream = material(0xe9f1ff);
    const amber = material(0xe5ae59);
    const dark = material(0x26364e);
    const white = material(0xffffff);
    const pink = material(0xdba08c);

    function mesh(geometry: THREE.BufferGeometry, mat: THREE.Material, parent: THREE.Object3D = group) {
      geometries.add(geometry);
      const shape = new THREE.Mesh(geometry, mat);
      parent.add(shape);
      return shape;
    }
    function sphere(radius: number, mat: THREE.Material, x: number, y: number, z: number, sx = 1, sy = 1, sz = 1, parent: THREE.Object3D = group) {
      const shape = mesh(new THREE.SphereGeometry(radius, 28, 20), mat, parent);
      shape.position.set(x, y, z);
      shape.scale.set(sx, sy, sz);
      return shape;
    }

    // Soft, round field guide with a leaf crest, a pale chest and a small neck scarf.
    sphere(0.87, blue, 0, -0.2, 0, 0.9, 1.1, 0.77);
    sphere(0.73, cream, 0, -0.38, 0.42, 0.86, 0.95, 0.48);
    const head = new THREE.Group();
    head.position.set(0, 0.75, 0.05);
    group.add(head);
    sphere(0.72, blue, 0, 0, 0, 1, 0.93, 0.88, head);
    const crest = sphere(0.25, darkBlue, 0.06, 0.69, -0.02, 0.52, 1.1, 0.28, head);
    crest.rotation.z = -0.35;
    sphere(0.22, blue, -0.12, 0.65, -0.04, 0.4, 0.85, 0.3, head).rotation.z = 0.36;
    const leftEye = sphere(0.095, dark, -0.255, 0.08, 0.58, 0.82, 1.05, 0.48, head);
    const rightEye = sphere(0.095, dark, 0.255, 0.08, 0.58, 0.82, 1.05, 0.48, head);
    sphere(0.025, white, -0.275, 0.11, 0.623, 1, 1, 0.5, head);
    sphere(0.025, white, 0.235, 0.11, 0.623, 1, 1, 0.5, head);
    sphere(0.115, pink, -0.4, -0.12, 0.49, 1.15, 0.43, 0.38, head);
    sphere(0.115, pink, 0.4, -0.12, 0.49, 1.15, 0.43, 0.38, head);
    sphere(0.2, amber, 0, -0.11, 0.64, 1.1, 0.4, 0.95, head);
    const lowerBeak = sphere(0.16, amber, 0, -0.21, 0.62, 1.05, 0.3, 0.87, head);
    const mouth = sphere(0.13, dark, 0, -0.175, 0.655, 1.05, 0.03, 0.72, head);
    const leftWing = sphere(0.48, darkBlue, -0.73, -0.16, -0.03, 0.45, 1.05, 0.52);
    const rightWing = sphere(0.48, darkBlue, 0.73, -0.16, -0.03, 0.45, 1.05, 0.52);
    leftWing.rotation.z = -0.2;
    rightWing.rotation.z = 0.2;
    sphere(0.25, amber, -0.3, -1.08, 0.1, 1.05, 0.34, 1.2);
    sphere(0.25, amber, 0.3, -1.08, 0.1, 1.05, 0.34, 1.2);
    const scarf = mesh(new THREE.TorusGeometry(0.48, 0.08, 12, 40), material(0xc3d7f7));
    scarf.position.set(0, 0.32, 0.05);
    scarf.rotation.x = Math.PI / 2;
    const scarfTail = mesh(new THREE.BoxGeometry(0.16, 0.37, 0.06), scarf.material);
    scarfTail.position.set(0.25, 0.1, 0.67);
    scarfTail.rotation.z = 0.2;
    const platform = mesh(new THREE.CylinderGeometry(1.45, 1.53, 0.13, 52), material(0xdce6f6), scene);
    platform.position.set(0, -1.25, 0);
    const ring = mesh(new THREE.TorusGeometry(1.68, 0.018, 8, 64), material(0xb6caed), scene);
    ring.rotation.x = Math.PI / 2;
    ring.position.y = -1.26;

    let previousUpdate = performance.now();
    const update = (now: number) => {
      const delta = Math.min(.1, Math.max(0, (now - previousUpdate) / 1000));
      previousUpdate = now;
      const { phase: current, since } = phaseRef.current;
      const time = (now - startTime) / 1000;
      const reduced = motion.matches;
      const pose = avatarPose(current, presentationRef.current, playbackRef?.current, time, (now - since) / 1000, reduced);
      const blend = (from: number, to: number) => reduced ? to : THREE.MathUtils.damp(from, to, 9, delta);
      group.position.y = pose.breath * .018;
      group.rotation.x = blend(group.rotation.x, pose.lean);
      head.rotation.x = blend(head.rotation.x, pose.pitch);
      head.rotation.y = blend(head.rotation.y, pose.yaw * 1.5);
      head.rotation.z = blend(head.rotation.z, pose.roll * 1.6);
      leftWing.rotation.z = blend(leftWing.rotation.z, -.2 - pose.lean - pose.arms);
      rightWing.rotation.z = blend(rightWing.rotation.z, .2 + pose.lean + pose.arms);
      leftEye.scale.y = rightEye.scale.y = 1.05 - pose.blink * .88;
      const lip = mouthFrame(playbackRef?.current, current === 'speaking', time, reduced);
      const opening = lip.weight;
      lowerBeak.position.y = -0.21 - opening * 0.08;
      mouth.scale.y = 0.03 + opening * 0.48;
      mouth.scale.x = lip.vowel === 'i' || lip.vowel === 'e' ? 1.4 : lip.vowel === 'u' || lip.vowel === 'o' ? 0.7 : 1.05;
    };

    const render = () => {
      if (disposed || failed || document.hidden) return;
      try {
        update(performance.now());
        renderer.render(scene, camera);
      } catch { fail(); }
    };
    const fail = () => {
      if (disposed || failed) return;
      failed = true;
      window.cancelAnimationFrame(frame);
      unavailableRef.current();
    };
    renderRef.current = render;
    const animate = (time: number) => {
      if (disposed || failed || document.hidden || (motion.matches && phaseRef.current.phase !== 'speaking')) { frame = 0; return; }
      // Modest 30fps presentation, independent of the conversation request loop.
      if (time - lastTime > 32) { render(); lastTime = time; }
      if (!failed) frame = window.requestAnimationFrame(animate);
    };
    const refreshAnimation = () => {
      window.cancelAnimationFrame(frame);
      frame = 0;
      previousUpdate = performance.now();
      render();
      if (!disposed && !failed && !document.hidden && (!motion.matches || phaseRef.current.phase === 'speaking')) frame = window.requestAnimationFrame(animate);
    };
    renderRef.current = refreshAnimation;
    const resize = () => {
      const width = Math.max(1, host.clientWidth);
      const height = Math.max(1, host.clientHeight);
      const aspect = width / height;
      const halfHeight = immersive ? Math.max(1.7, 1.75 / aspect) : 2.1;
      camera.left = -halfHeight * aspect;
      camera.right = halfHeight * aspect;
      camera.top = halfHeight;
      camera.bottom = -halfHeight;
      camera.updateProjectionMatrix();
      renderer.setSize(width, height, false);
      render();
    };
    const lost = (event: Event) => { event.preventDefault(); fail(); };
    renderer.domElement.addEventListener('webglcontextlost', lost);
    const observer = typeof ResizeObserver === 'undefined' ? null : new ResizeObserver(resize);
    if (observer) observer.observe(host);
    else window.addEventListener('resize', resize);
    motion.addEventListener('change', refreshAnimation);
    document.addEventListener('visibilitychange', refreshAnimation);
    resize();
    refreshAnimation();

    return () => {
      disposed = true;
      renderRef.current = null;
      window.cancelAnimationFrame(frame);
      observer?.disconnect();
      window.removeEventListener('resize', resize);
      motion.removeEventListener('change', refreshAnimation);
      document.removeEventListener('visibilitychange', refreshAnimation);
      renderer.domElement.removeEventListener('webglcontextlost', lost);
      geometries.forEach(value => value.dispose());
      materials.forEach(value => value.dispose());
      scene.clear();
      renderer.renderLists.dispose();
      renderer.dispose();
      try { renderer.forceContextLoss(); } catch { /* Already lost or unavailable. */ }
      renderer.domElement.remove();
    };
  }, [immersive, playbackRef]);

  useEffect(() => { renderRef.current?.(); }, [phase,presentation]);
  return <div className="avatar-stage" ref={hostRef} aria-hidden="true" />;
}
