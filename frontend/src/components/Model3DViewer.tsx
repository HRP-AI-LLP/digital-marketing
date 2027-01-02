// A 3D model (.glb) you turn with the mouse or a finger: drag to rotate all the way round (360°), scroll or pinch to
// zoom, right-drag to move. Used for a kids character's 3D model (Kids Social → Characters → the character's pack).
import { useEffect, useRef, useState } from "react";
import * as THREE from "three";
import { OrbitControls } from "three/examples/jsm/controls/OrbitControls.js";
import { GLTFLoader } from "three/examples/jsm/loaders/GLTFLoader.js";

export function Model3DViewer({ url, height = 360, autoRotate = true }: { url: string; height?: number; autoRotate?: boolean }) {
  const box = useRef<HTMLDivElement>(null);
  const [err, setErr] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  useEffect(() => {
    const el = box.current;
    if (!el) return;
    const w = el.clientWidth || 480;
    const renderer = new THREE.WebGLRenderer({ antialias: true, alpha: true });
    renderer.setPixelRatio(Math.min(window.devicePixelRatio, 2));
    renderer.setSize(w, height);
    renderer.outputColorSpace = THREE.SRGBColorSpace;
    el.appendChild(renderer.domElement);
    const scene = new THREE.Scene();
    const camera = new THREE.PerspectiveCamera(35, w / height, 0.01, 100);
    camera.position.set(0, 0.2, 2.6);
    scene.add(new THREE.HemisphereLight(0xffffff, 0xbbbbcc, 1.6));
    const sun = new THREE.DirectionalLight(0xffffff, 1.4);
    sun.position.set(2, 3, 2);
    scene.add(sun);
    const back = new THREE.DirectionalLight(0xffffff, 0.6);
    back.position.set(-2, 1, -2);
    scene.add(back);
    const controls = new OrbitControls(camera, renderer.domElement);
    controls.enableDamping = true;
    controls.autoRotate = autoRotate;
    controls.autoRotateSpeed = 1.5;
    controls.minDistance = 0.6;
    controls.maxDistance = 8;
    let stop = false;
    new GLTFLoader().load(url, (gltf) => {
      const model = gltf.scene;
      const bounds = new THREE.Box3().setFromObject(model);
      const size = bounds.getSize(new THREE.Vector3());
      const centre = bounds.getCenter(new THREE.Vector3());
      const k = 1.4 / Math.max(size.x, size.y, size.z || 1);
      model.scale.setScalar(k);
      model.position.sub(centre.multiplyScalar(k));
      scene.add(model);
      setLoading(false);
    }, undefined, () => { setErr("The 3D model couldn't be loaded."); setLoading(false); });
    const stopSpin = () => { controls.autoRotate = false; };
    renderer.domElement.addEventListener("pointerdown", stopSpin);
    const loop = () => {
      if (stop) return;
      controls.update();
      renderer.render(scene, camera);
      requestAnimationFrame(loop);
    };
    loop();
    const onResize = () => {
      const nw = el.clientWidth || w;
      renderer.setSize(nw, height);
      camera.aspect = nw / height;
      camera.updateProjectionMatrix();
    };
    window.addEventListener("resize", onResize);
    return () => {
      stop = true;
      window.removeEventListener("resize", onResize);
      renderer.domElement.removeEventListener("pointerdown", stopSpin);
      controls.dispose();
      renderer.dispose();
      el.removeChild(renderer.domElement);
    };
  }, [url, height, autoRotate]);
  return (
    <div className="relative overflow-hidden rounded-xl border border-line" style={{ height, background: "radial-gradient(circle at 50% 40%, #ffffff, #e9eef5)" }}>
      <div ref={box} className="h-full w-full cursor-grab active:cursor-grabbing" />
      {loading && <div className="absolute inset-0 flex items-center justify-center text-sm text-muted">Loading the 3D model…</div>}
      {err && <div className="absolute inset-0 flex items-center justify-center text-sm text-red-700">{err}</div>}
      <div className="pointer-events-none absolute bottom-2 left-0 right-0 text-center text-[11px] text-muted">Drag to turn all the way round · scroll to zoom · right-drag to move</div>
    </div>
  );
}
