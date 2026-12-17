import * as THREE from 'three';
import { OrbitControls } from 'three/addons/controls/OrbitControls.js';

const EARTH_RADIUS_KM = 6371.0;
const S = 1 / EARTH_RADIUS_KM;

const TYPE_COLORS = {
  PAY: new THREE.Color('#6fe7ff'),
  DEB: new THREE.Color('#ffb15c'),
  RB: new THREE.Color('#ff6ad5'),
  UNK: new THREE.Color('#9aa8bd'),
  FLEET: new THREE.Color('#5dffb0'),
};

function ecefToWorld(ecefKm, scale = S) {
  // World frame: X = ECEF X, Y = ECEF Z (north), Z = -ECEF Y.
  return new THREE.Vector3(ecefKm[0] * scale, ecefKm[2] * scale, -ecefKm[1] * scale);
}

function makeGlowTexture(inner = 'rgba(255,255,255,1)', outer = 'rgba(255,255,255,0)') {
  const size = 64;
  const c = document.createElement('canvas');
  c.width = c.height = size;
  const ctx = c.getContext('2d');
  const g = ctx.createRadialGradient(size / 2, size / 2, 0, size / 2, size / 2, size / 2);
  g.addColorStop(0, inner);
  g.addColorStop(0.22, 'rgba(255,255,255,0.95)');
  g.addColorStop(0.5, 'rgba(255,255,255,0.32)');
  g.addColorStop(1, outer);
  ctx.fillStyle = g;
  ctx.fillRect(0, 0, size, size);
  const tex = new THREE.CanvasTexture(c);
  tex.needsUpdate = true;
  return tex;
}

export class GlobeScene {
  constructor(canvas, { onObjectClick } = {}) {
    this.canvas = canvas;
    this.container = canvas.parentElement;
    this.onObjectClick = onObjectClick || (() => {});
    this.scene = new THREE.Scene();
    this.camera = new THREE.PerspectiveCamera(38, 1, 0.01, 200);
    this.defaultCam = new THREE.Vector3(2.45, 1.35, 2.55);
    this.camera.position.copy(this.defaultCam);
    this.renderer = new THREE.WebGLRenderer({ canvas, antialias: true, alpha: true, powerPreference: 'high-performance' });
    this.renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
    this.renderer.outputColorSpace = THREE.SRGBColorSpace;
    this.renderer.toneMapping = THREE.ACESFilmicToneMapping;
    this.renderer.toneMappingExposure = 1.12;
    this.controls = new OrbitControls(this.camera, canvas);
    this.controls.enableDamping = true;
    this.controls.dampingFactor = 0.065;
    this.controls.enablePan = false;
    this.controls.rotateSpeed = 0.52;
    this.controls.zoomSpeed = 0.8;
    this.controls.minDistance = 1.28;
    this.controls.maxDistance = 10;
    this.controls.target.set(0, 0, 0);

    this.glowTex = makeGlowTexture();
    this.clock = new THREE.Clock();
    this.objectCount = 0;
    this.compact = null;
    this.fleetSet = new Set();
    this.latestPositions = null;
    this.layers = { payloads: true, debris: true, fleet: true, orbits: true };
    this.pointGroups = {};
    this.selectedGroup = new THREE.Group();
    this.scene.add(this.selectedGroup);
    this.camTween = null;
    this.pulseTime = 0;

    this._buildScene();
    this._bindEvents();
    this._resize();
    this._animate();
  }

  _buildScene() {
    const scene = this.scene;

    // Starfield
    const starGeo = new THREE.BufferGeometry();
    const starCount = 4200;
    const starPos = new Float32Array(starCount * 3);
    const starCol = new Float32Array(starCount * 3);
    const starRng = (() => {
      let seed = 1337;
      return () => {
        seed = (seed * 16807) % 2147483647;
        return (seed - 1) / 2147483646;
      };
    })();
    for (let i = 0; i < starCount; i++) {
      const r = 28 + starRng() * 55;
      const theta = starRng() * Math.PI * 2;
      const phi = Math.acos(2 * starRng() - 1);
      starPos[i * 3] = r * Math.sin(phi) * Math.cos(theta);
      starPos[i * 3 + 1] = r * Math.cos(phi);
      starPos[i * 3 + 2] = r * Math.sin(phi) * Math.sin(theta);
      const tint = starRng();
      const c = tint < 0.2 ? [0.7, 0.82, 1.0] : tint < 0.35 ? [1.0, 0.86, 0.68] : [0.9, 0.95, 1.0];
      const b = 0.35 + starRng() * 0.65;
      starCol[i * 3] = c[0] * b;
      starCol[i * 3 + 1] = c[1] * b;
      starCol[i * 3 + 2] = c[2] * b;
    }
    starGeo.setAttribute('position', new THREE.BufferAttribute(starPos, 3));
    starGeo.setAttribute('color', new THREE.BufferAttribute(starCol, 3));
    const stars = new THREE.Points(
      starGeo,
      new THREE.PointsMaterial({ size: 0.14, map: this.glowTex, vertexColors: true, transparent: true, opacity: 0.85, depthWrite: false, blending: THREE.AdditiveBlending, sizeAttenuation: true })
    );
    scene.add(stars);

    // Earth
    const loader = new THREE.TextureLoader();
    const earthMap = loader.load('/textures/earth_atmos_2048.jpg');
    earthMap.colorSpace = THREE.SRGBColorSpace;
    earthMap.anisotropy = 8;
    const earthSpec = loader.load('/textures/earth_specular_2048.jpg');
    const earthNormal = loader.load('/textures/earth_normal_2048.jpg');
    const earthGeo = new THREE.SphereGeometry(1, 96, 64);
    const earthMat = new THREE.MeshPhongMaterial({
      map: earthMap,
      specularMap: earthSpec,
      normalMap: earthNormal,
      normalScale: new THREE.Vector2(0.55, 0.55),
      specular: new THREE.Color('#2e5f8f'),
      shininess: 16,
      emissive: new THREE.Color('#06101e'),
      emissiveIntensity: 0.55,
    });
    this.earth = new THREE.Mesh(earthGeo, earthMat);
    scene.add(this.earth);

    // Cloud layer
    const cloudTex = loader.load('/textures/earth_clouds_1024.png');
    const cloudMat = new THREE.MeshBasicMaterial({
      map: cloudTex,
      transparent: true,
      opacity: 0.26,
      depthWrite: false,
      blending: THREE.AdditiveBlending,
    });
    this.clouds = new THREE.Mesh(new THREE.SphereGeometry(1.007, 72, 48), cloudMat);
    scene.add(this.clouds);

    // Atmosphere rim glow
    const atmoMat = new THREE.ShaderMaterial({
      uniforms: { uColor: { value: new THREE.Color('#3aa9ff') } },
      vertexShader: `
        varying vec3 vNormal;
        void main() {
          vNormal = normalize(normalMatrix * normal);
          gl_Position = projectionMatrix * modelViewMatrix * vec4(position, 1.0);
        }
      `,
      fragmentShader: `
        uniform vec3 uColor;
        varying vec3 vNormal;
        void main() {
          float intensity = pow(0.62 - dot(vNormal, vec3(0.0, 0.0, 1.0)), 2.6);
          gl_FragColor = vec4(uColor, 1.0) * intensity * 1.35;
        }
      `,
      blending: THREE.AdditiveBlending,
      side: THREE.BackSide,
      transparent: true,
      depthWrite: false,
    });
    const atmosphere = new THREE.Mesh(new THREE.SphereGeometry(1.055, 64, 48), atmoMat);
    scene.add(atmosphere);

    // Outer soft halo sprite
    const halo = new THREE.Sprite(
      new THREE.SpriteMaterial({ map: makeGlowTexture('rgba(70,160,255,0.55)', 'rgba(70,160,255,0)'), transparent: true, depthWrite: false, blending: THREE.AdditiveBlending, opacity: 0.7 })
    );
    halo.scale.set(3.6, 3.6, 1);
    scene.add(halo);

    // Lighting
    const sun = new THREE.DirectionalLight('#fff6e8', 2.4);
    sun.position.set(4.5, 2.6, 3.6);
    scene.add(sun);
    const fill = new THREE.DirectionalLight('#4b7dff', 0.55);
    fill.position.set(-4, -1.5, -3);
    scene.add(fill);
    scene.add(new THREE.AmbientLight('#33557f', 0.72));

    // Subtle equatorial/orbital reference ring
    const ringGeo = new THREE.BufferGeometry();
    const ringPts = [];
    for (let i = 0; i <= 256; i++) {
      const a = (i / 256) * Math.PI * 2;
      ringPts.push(new THREE.Vector3(Math.cos(a) * 1.0, 0, Math.sin(a) * 1.0));
    }
    ringGeo.setFromPoints(ringPts);
    const ring = new THREE.Line(ringGeo, new THREE.LineBasicMaterial({ color: '#4de3ff', transparent: true, opacity: 0.12 }));
    scene.add(ring);
  }

  configureCatalog(compact, fleetIndices) {
    this.compact = compact;
    this.fleetSet = new Set(fleetIndices || compact.fleet_indices || []);
    // Remove existing point layers.
    for (const g of Object.values(this.pointGroups)) {
      this.scene.remove(g.points);
      g.points.geometry.dispose();
      g.points.material.dispose();
    }
    this.pointGroups = {};
    const names = compact.names || [];
    const types = compact.types || [];
    const n = names.length;
    this.objectCount = n;
    const buckets = {
      payloads: { indices: [], color: TYPE_COLORS.PAY, size: 0.019, opacity: 0.95 },
      debris: { indices: [], color: TYPE_COLORS.DEB, size: 0.016, opacity: 0.86 },
      other: { indices: [], color: TYPE_COLORS.RB, size: 0.017, opacity: 0.88 },
      fleet: { indices: [], color: TYPE_COLORS.FLEET, size: 0.046, opacity: 1.0 },
    };
    for (let i = 0; i < n; i++) {
      if (this.fleetSet.has(i)) {
        buckets.fleet.indices.push(i);
      } else if (types[i] === 'PAY') {
        buckets.payloads.indices.push(i);
      } else if (types[i] === 'DEB') {
        buckets.debris.indices.push(i);
      } else {
        buckets.other.indices.push(i);
      }
    }
    for (const [key, b] of Object.entries(buckets)) {
      if (!b.indices.length) continue;
      const geo = new THREE.BufferGeometry();
      const pos = new Float32Array(b.indices.length * 3);
      geo.setAttribute('position', new THREE.BufferAttribute(pos, 3));
      const mat = new THREE.PointsMaterial({
        color: b.color,
        size: b.size,
        map: this.glowTex,
        transparent: true,
        opacity: b.opacity,
        depthWrite: false,
        depthTest: true,
        blending: THREE.AdditiveBlending,
        sizeAttenuation: true,
        alphaTest: 0.02,
      });
      const points = new THREE.Points(geo, mat);
      points.frustumCulled = false;
      this.scene.add(points);
      this.pointGroups[key] = { points, indices: b.indices, positions: pos };
      if (key === 'fleet') this.fleetPoints = points;
      if (key === 'payloads') this.payloadPoints = points;
      if (key === 'debris') this.debrisPoints = points;
      if (key === 'other') this.otherPoints = points;
    }
    this._applyLayers();
    if (this.latestPositions) this.updatePositions(this.latestPositions);
  }

  _applyLayers() {
    for (const [key, g] of Object.entries(this.pointGroups)) {
      if (key === 'fleet') g.points.visible = this.layers.fleet;
      else if (key === 'payloads') g.points.visible = this.layers.payloads;
      else if (key === 'debris' || key === 'other') g.points.visible = this.layers.debris;
    }
    this.selectedGroup.visible = this.layers.orbits;
  }

  setLayer(name, visible) {
    this.layers[name] = visible;
    this._applyLayers();
  }

  updatePositions(floatArray) {
    // floatArray layout: [magic, t_s, x0,y0,z0, x1,y1,z1, ...] in ECEF km.
    this.latestPositions = floatArray;
    if (!this.compact) return;
    const n = this.objectCount;
    const total = (floatArray.length - 2) / 3;
    const count = Math.min(n, total);
    for (const g of Object.values(this.pointGroups)) {
      const out = g.positions;
      const indices = g.indices;
      for (let j = 0; j < indices.length; j++) {
        const i = indices[j];
        if (i >= count) {
          out[j * 3] = 0; out[j * 3 + 1] = 0; out[j * 3 + 2] = 0;
          continue;
        }
        const b = 2 + i * 3;
        out[j * 3] = floatArray[b] * S;
        out[j * 3 + 1] = floatArray[b + 2] * S;
        out[j * 3 + 2] = -floatArray[b + 1] * S;
      }
      g.points.geometry.attributes.position.needsUpdate = true;
    }
  }

  setSelectedEvent(detail) {
    while (this.selectedGroup.children.length) {
      const child = this.selectedGroup.children.pop();
      if (child.geometry) child.geometry.dispose();
      if (child.material) {
        if (child.material.map && child.material.map !== this.glowTex) child.material.map.dispose();
        child.material.dispose();
      }
    }
    this.selectedObjects = [];
    if (!detail || !detail.geometry) return;
    const g = detail.geometry;
    const makeOrbit = (ecefList, color, opacity) => {
      if (!ecefList || !ecefList.length) return;
      const pts = ecefList.map((p) => ecefToWorld(p));
      const geo = new THREE.BufferGeometry().setFromPoints(pts);
      const mat = new THREE.LineBasicMaterial({ color, transparent: true, opacity, blending: THREE.AdditiveBlending, depthWrite: false });
      const line = new THREE.Line(geo, mat);
      line.frustumCulled = false;
      this.selectedGroup.add(line);
    };
    const isFleet1 = detail.object1?.fleet;
    const isFleet2 = detail.object2?.fleet;
    makeOrbit(g.object1_orbit_ecef_km, isFleet1 ? '#5dffb0' : '#4de3ff', 0.7);
    makeOrbit(g.object2_orbit_ecef_km, isFleet2 ? '#5dffb0' : '#ffb15c', 0.78);

    // TCA marker at the primary object's location and midpoint line.
    const p1 = g.object1_eci_km;
    const p2 = g.object2_eci_km;
    const ecef1 = g.tca_ecef_km || null;
    const markerPos = ecef1 ? ecefToWorld(ecef1) : ecefToWorld(g.object1_eci_km);
    const marker = new THREE.Sprite(
      new THREE.SpriteMaterial({ map: this.glowTex, color: '#ff4d6d', transparent: true, opacity: 0.95, depthWrite: false, blending: THREE.AdditiveBlending })
    );
    marker.position.copy(markerPos);
    marker.scale.setScalar(0.075);
    this.selectedGroup.add(marker);
    this.tcaMarker = marker;

    const ring = new THREE.Mesh(
      new THREE.RingGeometry(0.026, 0.032, 40),
      new THREE.MeshBasicMaterial({ color: '#ffb547', transparent: true, opacity: 0.9, side: THREE.DoubleSide, blending: THREE.AdditiveBlending, depthWrite: false })
    );
    ring.position.copy(markerPos);
    ring.lookAt(this.camera.position);
    this.selectedGroup.add(ring);
    this.tcaRing = ring;

    const radial = new THREE.Line(
      new THREE.BufferGeometry().setFromPoints([new THREE.Vector3(0, 0, 0), markerPos]),
      new THREE.LineBasicMaterial({ color: '#ff4d6d', transparent: true, opacity: 0.22, blending: THREE.AdditiveBlending, depthWrite: false })
    );
    this.selectedGroup.add(radial);

    // Current positions of the two objects, updated with the playback clock.
    const objDefs = [
      { obj: detail.object1, color: isFleet1 ? '#5dffb0' : '#4de3ff' },
      { obj: detail.object2, color: isFleet2 ? '#5dffb0' : '#ffb15c' },
    ];
    for (const def of objDefs) {
      if (!def.obj || def.obj.index == null) continue;
      const sprite = new THREE.Sprite(
        new THREE.SpriteMaterial({ map: this.glowTex, color: def.color, transparent: true, opacity: 0.95, depthWrite: false, blending: THREE.AdditiveBlending })
      );
      sprite.scale.setScalar(0.06);
      const rg = new THREE.Mesh(
        new THREE.RingGeometry(0.017, 0.023, 32),
        new THREE.MeshBasicMaterial({ color: def.color, transparent: true, opacity: 0.88, side: THREE.DoubleSide, blending: THREE.AdditiveBlending, depthWrite: false })
      );
      this.selectedGroup.add(sprite);
      this.selectedGroup.add(rg);
      this.selectedObjects.push({ index: def.obj.index, sprite, ring: rg });
    }
    this._applyLayers();
  }

  focusOnEvent(detail) {
    this.selectedObjects = [];
    if (!detail || !detail.geometry) return;
    const g = detail.geometry;
    let ecef = g.tca_ecef_km;
    if (!ecef) {
      const p1 = g.object1_eci_km;
      ecef = [p1[0], p1[1], p1[2]];
    }
    const dir = ecefToWorld(ecef).normalize();
    const dist = 2.15;
    const targetPos = dir.clone().multiplyScalar(dist);
    // Add a small tangent offset so the event sits slightly off-centre.
    const up = new THREE.Vector3(0, 1, 0);
    const tangent = new THREE.Vector3().crossVectors(dir, up).normalize();
    targetPos.addScaledVector(tangent, 0.35).addScaledVector(up, 0.2);
    this.camTween = { from: this.camera.position.clone(), to: targetPos, t: 0, duration: 1.15 };
  }

  resetView() {
    this.camTween = { from: this.camera.position.clone(), to: this.defaultCam.clone(), t: 0, duration: 0.9 };
    this.controls.target.set(0, 0, 0);
  }

  _bindEvents() {
    this.canvas.addEventListener('click', (ev) => {
      if (!this.compact || !this.latestPositions) return;
      const rect = this.canvas.getBoundingClientRect();
      const x = ev.clientX - rect.left;
      const y = ev.clientY - rect.top;
      if (x < 0 || y < 0 || x > rect.width || y > rect.height) return;
      const n = this.objectCount;
      const total = (this.latestPositions.length - 2) / 3;
      const count = Math.min(n, total);
      const v = new THREE.Vector3();
      let best = -1;
      let bestD = 15 * 15;
      const camDir = this.camera.position.clone().normalize();
      for (let i = 0; i < count; i++) {
        const b = 2 + i * 3;
        v.set(this.latestPositions[b] * S, this.latestPositions[b + 2] * S, -this.latestPositions[b + 1] * S);
        // Hide far-side objects behind Earth for picking.
        if (v.dot(camDir) < 0.02) continue;
        v.project(this.camera);
        if (v.z > 1 || v.z < -1) continue;
        const sx = (v.x * 0.5 + 0.5) * rect.width;
        const sy = (-v.y * 0.5 + 0.5) * rect.height;
        const d = (sx - x) * (sx - x) + (sy - y) * (sy - y);
        if (d < bestD) {
          bestD = d;
          best = i;
        }
      }
      if (best >= 0) {
        this.onObjectClick(best);
      }
    });
  }

  _resize() {
    const w = this.container.clientWidth || 800;
    const h = this.container.clientHeight || 600;
    if (w === this._lastW && h === this._lastH) return;
    this._lastW = w;
    this._lastH = h;
    this.renderer.setSize(w, h, false);
    this.camera.aspect = w / h;
    this.camera.updateProjectionMatrix();
  }

  _animate() {
    requestAnimationFrame(() => this._animate());
    const dt = Math.min(0.05, this.clock.getDelta());
    this.pulseTime += dt;
    this._resize();
    if (this.camTween) {
      this.camTween.t += dt / this.camTween.duration;
      const k = Math.min(1, this.camTween.t);
      const e = 1 - Math.pow(1 - k, 3);
      this.camera.position.lerpVectors(this.camTween.from, this.camTween.to, e);
      if (k >= 1) this.camTween = null;
    }
    if (this.clouds) this.clouds.rotation.y += dt * 0.0035;
    if (this.fleetPoints) {
      this.fleetPoints.material.size = 0.044 + 0.01 * Math.sin(this.pulseTime * 2.2);
    }
    if (this.tcaMarker) {
      const s = 0.075 + 0.015 * Math.sin(this.pulseTime * 3.2);
      this.tcaMarker.scale.setScalar(s);
    }
    if (this.tcaRing) {
      this.tcaRing.lookAt(this.camera.position);
      this.tcaRing.rotation.z += dt * 0.6;
    }
    if (this.selectedObjects && this.selectedObjects.length && this.latestPositions) {
      const arr = this.latestPositions;
      const total = (arr.length - 2) / 3;
      for (const so of this.selectedObjects) {
        if (so.index >= total) { so.sprite.visible = false; so.ring.visible = false; continue; }
        so.sprite.visible = true;
        so.ring.visible = true;
        const b = 2 + so.index * 3;
        const x = arr[b] * S;
        const y = arr[b + 2] * S;
        const z = -arr[b + 1] * S;
        so.sprite.position.set(x, y, z);
        so.ring.position.set(x, y, z);
        so.sprite.scale.setScalar(0.055 + 0.012 * Math.sin(this.pulseTime * 3.0));
        so.ring.lookAt(this.camera.position);
      }
    }
    this.controls.update();
    this.renderer.render(this.scene, this.camera);
  }
}

export { ecefToWorld, EARTH_RADIUS_KM };
