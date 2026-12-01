import { useEffect, useRef } from 'react';
import * as THREE from 'three';
import { GLTFLoader } from 'three/addons/loaders/GLTFLoader.js';
import { VRMLoaderPlugin, VRMUtils, type VRM } from '@pixiv/three-vrm';
import type { LocalVRM } from './vrmFile';
import { mouthFrame, type PlaybackRef } from './playback';
import { avatarActivity, avatarPose, type AvatarPhase, type Presentation } from './presentation';

const VOWEL_EXPRESSIONS = { a: 'aa', i: 'ih', u: 'ou', e: 'ee', o: 'oh' } as const;
export interface VRMDiagnostics { missingVowels: string[]; hasBlink: boolean }

export default function VRMScene({ model, phase, framing = 'portrait', immersive = false, closeUp = false, playbackRef, presentation, onReady, onError }: {
  model: LocalVRM; phase: AvatarPhase; playbackRef?: PlaybackRef;
  presentation?: Presentation;
  framing?: 'portrait'|'full';
  immersive?: boolean;
  closeUp?: boolean;
  onReady: (diagnostics: VRMDiagnostics) => void; onError: (message: string) => void;
}) {
  const hostRef = useRef<HTMLDivElement>(null);
  const phaseRef = useRef({ phase, since: performance.now() });
  if (avatarActivity(phaseRef.current.phase) !== avatarActivity(phase)) {
    phaseRef.current.since = performance.now();
  }
  phaseRef.current.phase = phase;
  const presentationRef = useRef(presentation);
  presentationRef.current=presentation;
  const readyRef = useRef(onReady);
  const errorRef = useRef(onError);
  const rerender = useRef<(() => void) | null>(null);
  const reframe = useRef<(() => void) | null>(null);
  const framingRef = useRef(framing);
  framingRef.current = framing;
  const immersiveRef = useRef(immersive);
  immersiveRef.current = immersive;
  const closeUpRef = useRef(closeUp);
  closeUpRef.current = closeUp;
  readyRef.current = onReady; errorRef.current = onError;
  useEffect(() => {
    const host = hostRef.current;
    if (!host) return;
    let renderer: THREE.WebGLRenderer;
    try { renderer = new THREE.WebGLRenderer({ alpha: true, antialias: window.innerWidth > 700, powerPreference: 'low-power' }); }
    catch { errorRef.current('この環境ではVRMを描画できません。標準ガイドか文字で続けてください。'); return; }
    let disposed = false, failed = false, frame = 0, previous = performance.now(), lastRender = 0;
    let vrm: VRM | null = null;
    const scene = new THREE.Scene();
    const camera = new THREE.PerspectiveCamera(30, 1, 0.05, 100);
    const motion = window.matchMedia('(prefers-reduced-motion: reduce)');
    const startTime = performance.now();
    const rootPosition = new THREE.Vector3();
    const rotation = new THREE.Quaternion();
    const targetRotation = new THREE.Quaternion();
    const euler = new THREE.Euler(0, 0, 0, 'YXZ');
    const gaze = new THREE.Object3D(); scene.add(gaze);
    const gazeTarget = new THREE.Vector3();
    const expressionWeights = { happy: 0, relaxed: 0 };
    let modelHeight = 1;
    let head: THREE.Object3D | null = null;
    let spine: THREE.Object3D | null = null;
    let chest: THREE.Object3D | null = null;
    let leftArm: THREE.Object3D | null = null;
    let rightArm: THREE.Object3D | null = null;
    const headBase = new THREE.Quaternion();
    const spineBase = new THREE.Quaternion();
    const chestBase = new THREE.Quaternion();
    const leftArmBase = new THREE.Quaternion();
    const rightArmBase = new THREE.Quaternion();
    let vowelNames: string[] = [];
    let blinkNames: string[] = [];
    const failure = (text: string) => {
      if (disposed || failed) return;
      failed = true; window.cancelAnimationFrame(frame); errorRef.current(text);
    };
    renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, window.innerWidth <= 700 ? 1 : 1.5));
    renderer.setClearColor(0x000000, 0); renderer.outputColorSpace = THREE.SRGBColorSpace;
    // Preserve pale skin and white fabric instead of clipping accumulated light.
    renderer.toneMapping = THREE.NeutralToneMapping; renderer.toneMappingExposure = 1;
    renderer.domElement.dataset.avatarCanvas = 'vrm'; renderer.domElement.setAttribute('aria-hidden', 'true');
    host.appendChild(renderer.domElement);
    const visitorStage = immersiveRef.current;
    scene.add(new THREE.HemisphereLight(0xffffff, visitorStage ? 0xc4b9ad : 0xb1bac6, .88));
    const key = new THREE.DirectionalLight(visitorStage ? 0xfff6e9 : 0xffffff, visitorStage ? 1.18 : 1.08);
    key.position.set(-3, visitorStage ? 2.8 : 4, 4);
    scene.add(key);
    const fill = new THREE.DirectionalLight(visitorStage ? 0xeaf3ff : 0xffffff, visitorStage ? .28 : .32);
    fill.position.set(4, 1.5, 3);
    scene.add(fill);
    const rim = new THREE.DirectionalLight(0xffffff, .14);
    rim.position.set(1, 3, -4);
    scene.add(rim);

    const rotateBone = (bone: THREE.Object3D | null, base: THREE.Quaternion, pitch: number, yaw: number, roll: number, blend: number) => {
      if (!bone) return;
      euler.set(pitch, yaw, roll);
      rotation.setFromEuler(euler);
      targetRotation.copy(base).multiply(rotation);
      bone.quaternion.slerp(targetRotation, blend);
    };

    const render = () => {
      if (disposed || failed || document.hidden) return;
      try {
        const now = performance.now();
        const clock = (now - startTime) / 1000;
        const delta = Math.min(Math.max((now - previous) / 1000, 0), .1);
        previous = now;
        if (vrm) {
          const { phase: state, since } = phaseRef.current;
          const playback = playbackRef?.current;
          const reduced = motion.matches;
          const pose = avatarPose(state, presentationRef.current, playback, clock, (now - since) / 1000, reduced);
          const blend = reduced ? 1 : 1 - Math.exp(-delta * 9);
          rotateBone(head, headBase, pose.pitch, pose.yaw, pose.roll, blend);
          rotateBone(spine, spineBase, pose.lean * .6, 0, 0, blend);
          rotateBone(chest, chestBase, pose.lean * .4 + pose.breath * .006, 0, 0, blend);
          if (immersiveRef.current) {
            rotateBone(leftArm, leftArmBase, 0, -pose.arms * .6, pose.arms, blend);
            rotateBone(rightArm, rightArmBase, 0, pose.arms * .6, -pose.arms, blend);
          }
          vrm.scene.position.copy(rootPosition);
          vrm.scene.position.y += pose.breath * modelHeight * .0015;
          gazeTarget.set(camera.position.x + pose.gazeX * modelHeight, camera.position.y + pose.gazeY * modelHeight, camera.position.z);
          gaze.position.lerp(gazeTarget, blend);

          const expressions = vrm.expressionManager;
          if (expressions) {
            const expressionName = pose.expression === 'warm' ? 'happy' : pose.expression === 'gentle' ? 'relaxed' : null;
            for (const name of ['happy', 'relaxed'] as const) {
              const expression = expressions.getExpression(name);
              if (!expression) continue;
              // The model may declare overrides. Mouth, blink and gaze always keep their own channels.
              const safe = expression.overrideMouth === 'none' && expression.overrideBlink === 'none' && expression.overrideLookAt === 'none';
              const weight = safe && name === expressionName ? pose.expressionWeight : 0;
              expressionWeights[name] += (weight - expressionWeights[name]) * blend;
              expressions.setValue(name, expressionWeights[name]);
            }
            const mouth = mouthFrame(playback, state === 'speaking', clock, reduced);
            const requested = VOWEL_EXPRESSIONS[mouth.vowel];
            const chosen = vowelNames.includes(requested) ? requested : vowelNames[0];
            const weight = mouth.weight * (chosen === requested ? 1 : .7);
            for (const name of vowelNames) expressions.setValue(name, name === chosen ? weight : 0);
            for (const name of blinkNames) expressions.setValue(name, pose.blink);
          }
          vrm.update(delta);
        }
        renderer.render(scene, camera);
      } catch {
        failure('VRMの描画を続けられません。標準ガイドへ戻して会話を続けられます。');
      }
    };
    const tick = (time: number) => {
      if (disposed || failed || document.hidden) { frame = 0; return; }
      if (time - lastRender >= 32) { render(); lastRender = time; }
      if (!failed && (!motion.matches || phaseRef.current.phase === 'speaking')) frame = window.requestAnimationFrame(tick);
      else frame = 0;
    };
    const restart = () => {
      window.cancelAnimationFrame(frame); frame = 0; previous = performance.now(); render();
      if (!disposed && !failed && !document.hidden && (!motion.matches || phaseRef.current.phase === 'speaking')) frame = window.requestAnimationFrame(tick);
    };
    rerender.current = restart;
    const resize = () => {
      const width = Math.max(1, host.clientWidth), height = Math.max(1, host.clientHeight);
      renderer.setSize(width, height, false); camera.aspect = width / height; reframe.current?.(); camera.updateProjectionMatrix(); render();
    };
    const manager = new THREE.LoadingManager();
    manager.setURLModifier(url => {
      if (url.startsWith('data:') || url.startsWith('blob:')) return url;
      throw new Error('External VRM dependencies are disabled');
    });
    const loader = new GLTFLoader(manager); loader.register(parser => new VRMLoaderPlugin(parser));
    void loader.parseAsync(model.bytes.slice(0), '').then(gltf => {
      const loaded = gltf.userData.vrm as VRM | undefined;
      if (disposed || failed) { if (loaded) VRMUtils.deepDispose(loaded.scene); else VRMUtils.deepDispose(gltf.scene); return; }
      if (!loaded || loaded.meta.metaVersion !== '1' || !loaded.humanoid.getNormalizedBoneNode('head')) {
        if (loaded) VRMUtils.deepDispose(loaded.scene); else VRMUtils.deepDispose(gltf.scene);
        failure('VRM 1.0の人体・表情情報を読み込めませんでした。'); return;
      }
      vrm = loaded;
      VRMUtils.combineSkeletons(vrm.scene); vrm.scene.updateMatrixWorld(true);
      const bounds = new THREE.Box3().setFromObject(vrm.scene), size = bounds.getSize(new THREE.Vector3());
      if (![size.x, size.y, size.z].every(Number.isFinite) || size.y <= 0 || size.y > 20) {
        failure('モデルの大きさを確認できません。別のVRMを選択してください。'); return;
      }
      const center = bounds.getCenter(new THREE.Vector3());
      vrm.scene.position.sub(new THREE.Vector3(center.x, bounds.min.y, center.z)); rootPosition.copy(vrm.scene.position);
      modelHeight = size.y;
      const height = modelHeight;
      camera.near = 0.05; camera.far = Math.max(30, height * 8); camera.updateProjectionMatrix();
      head = vrm.humanoid.getNormalizedBoneNode('head');
      spine = vrm.humanoid.getNormalizedBoneNode('spine');
      chest = vrm.humanoid.getNormalizedBoneNode('upperChest') ?? vrm.humanoid.getNormalizedBoneNode('chest');
      if (head) headBase.copy(head.quaternion);
      if (spine) spineBase.copy(spine.quaternion);
      if (chest) chestBase.copy(chest.quaternion);
      leftArm = vrm.humanoid.getNormalizedBoneNode('leftUpperArm');
      rightArm = vrm.humanoid.getNormalizedBoneNode('rightUpperArm');
      if (leftArm) {
        leftArm.rotation.z = -Math.PI * .38;
        leftArmBase.copy(leftArm.quaternion);
      }
      if (rightArm) {
        rightArm.rotation.z = Math.PI * .38;
        rightArmBase.copy(rightArm.quaternion);
      }
      vrm.scene.updateMatrixWorld(true);
      // Frame once from the resting rig, so a resize never recentres a moving head.
      const headAnchor = head?.getWorldPosition(new THREE.Vector3()) ?? new THREE.Vector3(0, height * .85, 0);
      const chestAnchor = chest?.getWorldPosition(new THREE.Vector3());
      const shoulders = leftArm && rightArm ? leftArm.getWorldPosition(new THREE.Vector3()).distanceTo(rightArm.getWorldPosition(new THREE.Vector3())) : height * .25;
      const chestHeight = THREE.MathUtils.clamp(chestAnchor?.y ?? headAnchor.y - height * .18, height * .52, height * .79);
      reframe.current = () => {
        const close = closeUpRef.current;
        const portrait = close || framingRef.current === 'portrait';
        const stage = immersiveRef.current;
        const portraitTop = close ? Math.max(height * 1.025, headAnchor.y + height * .07) : height * (stage ? 1.043 : 1.025);
        const portraitBottom = close ? headAnchor.y - height * .08 : chestHeight - height * (stage ? .108 : .08);
        const halfHeight = portrait ? (portraitTop - portraitBottom) * .5 : height * .54;
        const halfWidth = portrait ? Math.max(shoulders * (stage ? .86 : .72), height * .15) : size.x * .52;
        const focusX = portrait ? headAnchor.x : 0;
        const focusY = portrait ? (portraitTop + portraitBottom) * .5 : height * .51;
        const halfSpan = Math.max(halfHeight, halfWidth / Math.max(camera.aspect, .25));
        const depthMargin = close ? .14 : stage && portrait ? .25 : .35;
        const distance = halfSpan / Math.tan(THREE.MathUtils.degToRad(camera.fov / 2)) + Math.min(size.z * depthMargin, height * .15);
        camera.position.set(focusX, focusY + (close ? height * .035 : stage && portrait ? height * .08 : 0), distance);
        camera.lookAt(focusX, focusY, 0);
        camera.updateProjectionMatrix();
        gaze.position.copy(camera.position);
      };
      if (vrm.lookAt) vrm.lookAt.target = gaze;
      vrm.scene.traverse(object => { if ((object as THREE.Mesh).isMesh) object.frustumCulled = false; });
      scene.add(vrm.scene);
      const available = vrm.expressionManager?.expressionMap ?? {};
      vowelNames = Object.values(VOWEL_EXPRESSIONS).filter(name => !!available[name]);
      blinkNames = available.blink ? ['blink'] : ['blinkLeft', 'blinkRight'].filter(name => !!available[name]);
      if (phaseRef.current.phase === 'greeting') phaseRef.current.since = performance.now();
      readyRef.current({ missingVowels: Object.entries(VOWEL_EXPRESSIONS).filter(([, name]) => !available[name]).map(([vowel]) => vowel), hasBlink: blinkNames.length > 0 });
      reframe.current(); restart();
    }).catch(() => failure('VRMを読み込めませんでした。埋め込み形式・破損の有無を確認し、標準ガイドで続けてください。'));
    const contextLost = (event: Event) => { event.preventDefault(); failure('WebGLの接続が失われました。標準ガイドか文字で続けてください。'); };
    renderer.domElement.addEventListener('webglcontextlost', contextLost);
    const observer = typeof ResizeObserver === 'undefined' ? null : new ResizeObserver(resize);
    if (observer) observer.observe(host); else window.addEventListener('resize', resize);
    motion.addEventListener('change', restart); document.addEventListener('visibilitychange', restart); resize(); restart();
    return () => {
      disposed = true; rerender.current = null; reframe.current = null; window.cancelAnimationFrame(frame);
      observer?.disconnect(); window.removeEventListener('resize', resize); motion.removeEventListener('change', restart); document.removeEventListener('visibilitychange', restart);
      renderer.domElement.removeEventListener('webglcontextlost', contextLost);
      if (vrm) { vrm.scene.removeFromParent(); VRMUtils.deepDispose(vrm.scene); vrm = null; }
      scene.clear(); renderer.renderLists.dispose(); renderer.dispose();
      try { renderer.forceContextLoss(); } catch { /* Context may already be lost. */ }
      renderer.domElement.remove();
    };
  }, [model, playbackRef]);
  useEffect(() => { rerender.current?.(); }, [phase,presentation]);
  useEffect(() => { reframe.current?.(); rerender.current?.(); }, [framing, immersive, closeUp]);
  return <div className="avatar-stage vrm-stage" ref={hostRef} aria-label="VRMの3D表示" />;
}
