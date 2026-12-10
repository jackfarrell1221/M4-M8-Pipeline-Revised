import * as THREE from "./vendor/three/three.module.min.js";

const VIEWS = {
  iso: [1.3, -1.8, 1], front: [0, -1, 0], back: [0, 1, 0],
  left: [-1, 0, 0], right: [1, 0, 0], top: [0, -.0001, 1], bottom: [0, -.0001, -1],
};

export function createViewer(host) {
  const scene = new THREE.Scene();
  scene.background = new THREE.Color(0xe8eaec);
  const perspective = new THREE.PerspectiveCamera(34, 1, 0.1, 3000);
  const orthographic = new THREE.OrthographicCamera(-1, 1, 1, -1, 0.1, 3000);
  const renderer = new THREE.WebGLRenderer({ antialias: true });
  renderer.setPixelRatio(Math.min(devicePixelRatio, 2));
  renderer.domElement.setAttribute("aria-label", "Interactive seat bracket. Drag to rotate, scroll to zoom, or select an interface.");
  host.append(renderer.domElement);

  scene.add(new THREE.HemisphereLight(0xffffff, 0x637084, 2.1));
  for (const [color, intensity, pos] of [[0xffffff, 1.65, [70, -80, 135]], [0xbfdbff, .62, [-80, 65, 55]]]) {
    const light = new THREE.DirectionalLight(color, intensity);
    light.position.set(...pos);
    scene.add(light);
  }
  const grid = new THREE.GridHelper(1200, 120, 0xb3beca, 0xabb6c3);
  grid.rotation.x = Math.PI / 2;
  grid.position.z = -0.55;
  grid.material.transparent = true;
  grid.material.opacity = .33;
  scene.add(grid);

  const target = new THREE.Vector3();
  const direction = new THREE.Vector3();
  const ray = new THREE.Raycaster();
  const material = new THREE.MeshStandardMaterial({
    color: 0x9bacc1, roughness: .65, metalness: .1, side: THREE.DoubleSide,
  });
  const edgeMaterial = new THREE.LineBasicMaterial({ color: 0x718091, transparent: true, opacity: .75 });
  const overlayMaterial = new THREE.LineBasicMaterial({ color: 0x3d7fb0, opacity: .7, transparent: true, depthTest: false });
  let mesh, edges, blueprint, marker, regions = [];
  let camera = perspective, radius = 80, zoom = 1, aspect = 1;
  let angle = 0, elevation = .5, drag;

  function draw() { renderer.render(scene, camera); }

  function updateCamera() {
    const fit = Math.min(1, aspect);
    const fov = THREE.MathUtils.degToRad(perspective.fov);
    const distance = radius * 1.26 / (Math.sin(fov / 2) * fit) * zoom;
    const horizontal = Math.cos(elevation);
    direction.set(Math.cos(angle) * horizontal, Math.sin(angle) * horizontal, Math.sin(elevation));
    camera.position.copy(target).addScaledVector(direction, distance);
    camera.up.set(0, 0, 1);
    camera.lookAt(target);
    const height = radius * 1.31 * zoom / fit;
    orthographic.left = -height * aspect;
    orthographic.right = height * aspect;
    orthographic.top = height;
    orthographic.bottom = -height;
    orthographic.updateProjectionMatrix();
    draw();
  }

  function setView(name) {
    const [x, y, z] = VIEWS[name];
    angle = Math.atan2(y, x);
    elevation = Math.atan2(z, Math.hypot(x, y));
    camera = name === "iso" ? perspective : orthographic;
    zoom = 1;
    if (mesh) target.copy(mesh.geometry.boundingSphere.center);
    updateCamera();
  }

  function resize() {
    if (!host.clientWidth || !host.clientHeight) return;
    aspect = host.clientWidth / host.clientHeight;
    perspective.aspect = aspect;
    perspective.updateProjectionMatrix();
    renderer.setSize(host.clientWidth, host.clientHeight, false);
    updateCamera();
  }

  function clearMarker() {
    if (marker) {
      scene.remove(marker);
      marker.geometry.dispose();
      marker.material.dispose();
      marker = undefined;
    }
  }

  function clear() {
    clearMarker();
    if (mesh) {
      scene.remove(mesh, edges);
      mesh.geometry.dispose();
      edges.geometry.dispose();
      mesh = edges = undefined;
    }
    grid.visible = false;
    draw();
  }

  function load(data, tags = [], preserveCamera = false) {
    clear();
    const geometry = new THREE.BufferGeometry();
    geometry.setAttribute("position", new THREE.Float32BufferAttribute(data.vertices, 3));
    geometry.setIndex(data.triangles);
    geometry.computeVertexNormals();
    geometry.computeBoundingSphere();
    target.copy(geometry.boundingSphere.center);
    radius = geometry.boundingSphere.radius;
    mesh = new THREE.Mesh(geometry, material);
    edges = new THREE.LineSegments(new THREE.EdgesGeometry(geometry, 30), edgeMaterial);
    edges.visible = !material.wireframe;
    grid.visible = true;
    scene.add(mesh, edges);
    regions = tags.map(tag => ({
      ...tag,
      box: new THREE.Box3(new THREE.Vector3(...tag.bbox_min_mm), new THREE.Vector3(...tag.bbox_max_mm)),
    }));
    if (preserveCamera) updateCamera();
    else setView("iso");
  }

  function wireframe(on) {
    material.wireframe = on;
    if (edges) edges.visible = !on;
    draw();
  }

  function clearBlueprint() {
    if (blueprint) {
      scene.remove(blueprint);
      blueprint.geometry.dispose();
      blueprint = undefined;
      draw();
    }
  }

  function register() {
    if (!mesh) return false;
    clearBlueprint();
    blueprint = new THREE.LineSegments(new THREE.EdgesGeometry(mesh.geometry, 32), overlayMaterial);
    blueprint.visible = false;
    blueprint.renderOrder = 5;
    scene.add(blueprint);
    return true;
  }

  function showBlueprint(show) {
    if (blueprint) {
      blueprint.visible = show;
      draw();
    }
  }

  function selectRegion(tag, focus = false) {
    clearMarker();
    const match = regions.find(region => region.tag === tag);
    if (match) {
      marker = new THREE.Box3Helper(match.box, 0xc0821f);
      marker.material.depthTest = false;
      marker.renderOrder = 6;
      scene.add(marker);
      if (focus) {
        match.box.getCenter(target);
        zoom = .67;
        updateCamera();
      }
    }
    draw();
  }

  function pick(event) {
    if (!mesh) return;
    const bounds = renderer.domElement.getBoundingClientRect();
    const point = new THREE.Vector2(2 * (event.clientX - bounds.left) / bounds.width - 1,
                                    1 - 2 * (event.clientY - bounds.top) / bounds.height);
    ray.setFromCamera(point, camera);
    const hit = ray.intersectObject(mesh)[0];
    const matching = hit ? regions.filter(region => region.box.containsPoint(hit.point)) : [];
    matching.sort((a, b) => a.box.getSize(new THREE.Vector3()).lengthSq() -
                            b.box.getSize(new THREE.Vector3()).lengthSq());
    const tag = matching[0]?.tag || "";
    selectRegion(tag);
    host.dispatchEvent(new CustomEvent("interface", { detail: tag }));
  }

  const canvas = renderer.domElement;
  canvas.addEventListener("pointerdown", event => {
    if (event.button !== 0) return;
    drag = { x: event.clientX, y: event.clientY, distance: 0 };
    canvas.setPointerCapture(event.pointerId);
  });
  canvas.addEventListener("pointermove", event => {
    if (!drag) return;
    const dx = event.clientX - drag.x;
    const dy = event.clientY - drag.y;
    drag = { x: event.clientX, y: event.clientY, distance: drag.distance + Math.hypot(dx, dy) };
    if (drag.distance <= 3) return;
    camera = perspective;
    angle -= dx * .008;
    elevation = THREE.MathUtils.clamp(elevation + dy * .008, -1.53, 1.53);
    host.dispatchEvent(new Event("orbit"));
    updateCamera();
  });
  canvas.addEventListener("pointerup", event => {
    if (drag?.distance <= 3) pick(event);
    drag = null;
  });
  for (const event of ["pointercancel", "lostpointercapture"]) {
    canvas.addEventListener(event, () => { drag = null; });
  }
  canvas.addEventListener("wheel", event => {
    event.preventDefault();
    zoom = THREE.MathUtils.clamp(zoom * Math.exp(event.deltaY * .001), .4, 2.8);
    updateCamera();
  }, { passive: false });

  new ResizeObserver(resize).observe(host);
  grid.visible = false;
  setView("iso");
  return { load, clear, setView, wireframe, resize, register, showBlueprint, clearBlueprint, selectRegion };
}
