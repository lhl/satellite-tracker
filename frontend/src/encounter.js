import * as THREE from 'three';

function makeLabelSprite(text, color = '#4de3ff') {
  const c = document.createElement('canvas');
  c.width = 192;
  c.height = 48;
  const ctx = c.getContext('2d');
  ctx.font = '600 22px "JetBrains Mono", monospace';
  ctx.fillStyle = color;
  ctx.textAlign = 'center';
  ctx.textBaseline = 'middle';
  ctx.fillText(text, 96, 24);
  const tex = new THREE.CanvasTexture(c);
  tex.colorSpace = THREE.SRGBColorSpace;
  const mat = new THREE.SpriteMaterial({ map: tex, transparent: true, depthWrite: false, depthTest: false, opacity: 0.95 });
  const sprite = new THREE.Sprite(mat);
  sprite.scale.set(0.44, 0.11, 1);
  return sprite;
}

export class EncounterScene {
  constructor(canvas) {
    this.canvas = canvas;
    this.container = canvas.parentElement;
    this.scene = new THREE.Scene();
    this.camera = new THREE.PerspectiveCamera(36, 1, 0.01, 80);
    this.camera.position.set(1.55, -2.05, 1.65);
    this.camera.lookAt(0, 0, 0);
    this.renderer = new THREE.WebGLRenderer({ canvas, antialias: true, alpha: true, powerPreference: 'high-performance' });
    this.renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
    this.renderer.outputColorSpace = THREE.SRGBColorSpace;
    this.renderer.toneMapping = THREE.ACESFilmicToneMapping;
    this.renderer.toneMappingExposure = 1.15;
    this.root = new THREE.Group();
    this.scene.add(this.root);
    this.scene.add(new THREE.AmbientLight('#7fa8d8', 1.6));
    const d1 = new THREE.DirectionalLight('#ffffff', 1.6);
    d1.position.set(3, -4, 6);
    this.scene.add(d1);
    this.clock = new THREE.Clock();
    this.viewRadius = 1;
    this.rotY = -0.55;
    this.rotX = 0.22;
    this.zoom = 1;
    this.dragging = false;
    this.lastX = 0;
    this.lastY = 0;
    this._hasDetail = false;
    this._lastW = 0;
    this._lastH = 0;
    this._bind();
    this._resize();
    this._animate();
  }

  _bind() {
    this.canvas.addEventListener('pointerdown', (e) => {
      this.dragging = true;
      this.lastX = e.clientX;
      this.lastY = e.clientY;
      this.canvas.setPointerCapture(e.pointerId);
    });
    this.canvas.addEventListener('pointermove', (e) => {
      if (!this.dragging) return;
      const dx = e.clientX - this.lastX;
      const dy = e.clientY - this.lastY;
      this.lastX = e.clientX;
      this.lastY = e.clientY;
      this.rotY += dx * 0.008;
      this.rotX = Math.max(-0.9, Math.min(1.1, this.rotX + dy * 0.008));
    });
    const end = (e) => {
      this.dragging = false;
      try { this.canvas.releasePointerCapture(e.pointerId); } catch (_) {}
    };
    this.canvas.addEventListener('pointerup', end);
    this.canvas.addEventListener('pointercancel', end);
    this.canvas.addEventListener('wheel', (e) => {
      e.preventDefault();
      this.zoom = Math.max(0.55, Math.min(2.4, this.zoom * (e.deltaY > 0 ? 1.08 : 0.92)));
    }, { passive: false });
  }

  _resize() {
    const w = this.container.clientWidth || 400;
    const h = this.container.clientHeight || 220;
    if (w === this._lastW && h === this._lastH) return;
    this._lastW = w;
    this._lastH = h;
    this.renderer.setSize(w, h, false);
    this.camera.aspect = w / h;
    this.camera.updateProjectionMatrix();
  }

  _clear() {
    while (this.root.children.length) {
      const child = this.root.children.pop();
      child.traverse?.((obj) => {
        if (obj.geometry) obj.geometry.dispose();
        if (obj.material) {
          if (obj.material.map) obj.material.map.dispose();
          obj.material.dispose();
        }
      });
    }
  }

  _addGrid() {
    const N = 8;
    const half = 1.05;
    const pts = [];
    for (let i = -N; i <= N; i++) {
      const t = (i / N) * half;
      pts.push(new THREE.Vector3(t, -half, 0), new THREE.Vector3(t, half, 0));
      pts.push(new THREE.Vector3(-half, t, 0), new THREE.Vector3(half, t, 0));
    }
    const geo = new THREE.BufferGeometry().setFromPoints(pts);
    const mat = new THREE.LineBasicMaterial({ color: '#2a5a84', transparent: true, opacity: 0.35 });
    const grid = new THREE.LineSegments(geo, mat);
    this.root.add(grid);
    // Central axes
    const axGeo = new THREE.BufferGeometry().setFromPoints([
      new THREE.Vector3(-half, 0, 0), new THREE.Vector3(half, 0, 0),
      new THREE.Vector3(0, -half, 0), new THREE.Vector3(0, half, 0),
      new THREE.Vector3(0, 0, -0.7), new THREE.Vector3(0, 0, 0.7),
    ]);
    const axes = new THREE.LineSegments(axGeo, new THREE.LineBasicMaterial({ color: '#4de3ff', transparent: true, opacity: 0.24 }));
    this.root.add(axes);
  }

  _ellipsePoints(sigmaMajor, sigmaMinor, angle, scale, n = 96) {
    const pts = [];
    const ca = Math.cos(angle);
    const sa = Math.sin(angle);
    for (let i = 0; i <= n; i++) {
      const t = (i / n) * Math.PI * 2;
      const x = sigmaMajor * Math.cos(t);
      const y = sigmaMinor * Math.sin(t);
      const rx = (x * ca - y * sa) / scale;
      const ry = (x * sa + y * ca) / scale;
      pts.push(new THREE.Vector3(rx, ry, 0.002));
    }
    return pts;
  }

  update(detail) {
    this._clear();
    this._hasDetail = !!(detail && detail.geometry);
    this._addGrid();
    if (!this._hasDetail) return;
    const g = detail.geometry;
    const miss = g.b_plane_miss_km || [0, 0];
    const missKm = Math.max(0.001, Math.hypot(miss[0], miss[1]));
    const sigMajor = Math.max(g.sigma_major_m / 1000, 0.002);
    const sigMinor = Math.max(g.sigma_minor_m / 1000, 0.002);
    const hbr = Math.max(g.hbr_km || 0.003, 0.001);
    const track = g.relative_track || [];
    let maxZ = 0.001;
    for (const p of track) maxZ = Math.max(maxZ, Math.abs(p.z_km));
    const viewR = Math.max(missKm * 1.8, sigMajor * 2.6, hbr * 10, 0.035);
    this.viewRadius = viewR;
    const norm = 1 / viewR;
    const zScale = (viewR * 0.95) / maxZ;

    // Covariance 1σ and 2σ ellipses centred on the predicted miss point.
    const mx = miss[0] * norm;
    const my = miss[1] * norm;
    const cov1 = this._ellipsePoints(sigMajor, sigMinor, g.cov_angle_rad || 0, viewR);
    const covGeo = new THREE.BufferGeometry().setFromPoints(cov1.map((p) => p.clone().add(new THREE.Vector3(mx, my, 0))));
    this.root.add(new THREE.Line(covGeo, new THREE.LineBasicMaterial({ color: '#9d7bff', transparent: true, opacity: 0.95, blending: THREE.AdditiveBlending })));
    const cov2 = this._ellipsePoints(sigMajor * 2, sigMinor * 2, g.cov_angle_rad || 0, viewR);
    const covGeo2 = new THREE.BufferGeometry().setFromPoints(cov2.map((p) => p.clone().add(new THREE.Vector3(mx, my, 0))));
    this.root.add(new THREE.Line(covGeo2, new THREE.LineBasicMaterial({ color: '#9d7bff', transparent: true, opacity: 0.32 })));

    // Hard-body disk/circle at origin.
    const hbrNorm = Math.max(hbr * norm, 0.032);
    const hbrPts = [];
    for (let i = 0; i <= 64; i++) {
      const t = (i / 64) * Math.PI * 2;
      hbrPts.push(new THREE.Vector3(Math.cos(t) * hbrNorm, Math.sin(t) * hbrNorm, 0.004));
    }
    const hbrGeo = new THREE.BufferGeometry().setFromPoints(hbrPts);
    this.root.add(new THREE.Line(hbrGeo, new THREE.LineBasicMaterial({ color: '#ff4d6d', transparent: true, opacity: 0.95 })));
    const hbrDisk = new THREE.Mesh(
      new THREE.CircleGeometry(hbrNorm, 40),
      new THREE.MeshBasicMaterial({ color: '#ff4d6d', transparent: true, opacity: 0.22, side: THREE.DoubleSide, depthWrite: false, blending: THREE.AdditiveBlending })
    );
    hbrDisk.position.z = 0.001;
    this.root.add(hbrDisk);
    const hbrLabel = makeLabelSprite('HBR', '#ff8fa3');
    hbrLabel.position.set(hbrNorm + 0.16, -hbrNorm - 0.04, 0.02);
    hbrLabel.scale.set(0.24, 0.06, 1);
    this.root.add(hbrLabel);

    // Miss vector from collision point (origin) to TCA point.
    const missVec = new THREE.Vector3(mx, my, 0);
    if (missVec.length() > 0.005) {
      const lineGeo = new THREE.BufferGeometry().setFromPoints([new THREE.Vector3(0, 0, 0.004), missVec.clone().setZ(0.004)]);
      this.root.add(new THREE.Line(lineGeo, new THREE.LineBasicMaterial({ color: '#ffb547', transparent: true, opacity: 0.95, blending: THREE.AdditiveBlending })));
      const dir = missVec.clone().normalize();
      const cone = new THREE.Mesh(
        new THREE.ConeGeometry(0.035, 0.11, 16),
        new THREE.MeshBasicMaterial({ color: '#ffb547', transparent: true, opacity: 0.95, blending: THREE.AdditiveBlending })
      );
      cone.position.copy(missVec).multiplyScalar(0.93);
      cone.quaternion.setFromUnitVectors(new THREE.Vector3(0, 1, 0), dir);
      this.root.add(cone);
    }

    // TCA marker.
    const tcaDot = new THREE.Mesh(
      new THREE.SphereGeometry(0.042, 20, 16),
      new THREE.MeshBasicMaterial({ color: '#ffb547', transparent: true, opacity: 1 })
    );
    tcaDot.position.set(mx, my, 0.02);
    this.root.add(tcaDot);
    const tcaHalo = new THREE.Mesh(
      new THREE.SphereGeometry(0.085, 20, 16),
      new THREE.MeshBasicMaterial({ color: '#ffb547', transparent: true, opacity: 0.2, blending: THREE.AdditiveBlending, depthWrite: false })
    );
    tcaHalo.position.set(mx, my, 0.02);
    this.root.add(tcaHalo);
    const tcaLabel = makeLabelSprite('TCA', '#ffd08a');
    tcaLabel.position.set(mx + 0.24, my + 0.14, 0.03);
    tcaLabel.scale.set(0.24, 0.06, 1);
    this.root.add(tcaLabel);

    // Relative trajectory in 3D (z is along relative velocity, compressed to fit).
    if (track.length > 1) {
      const pts = track.map((p) => new THREE.Vector3(p.x_km * norm, p.y_km * norm, p.z_km * zScale * norm));
      const geo = new THREE.BufferGeometry().setFromPoints(pts);
      const line = new THREE.Line(geo, new THREE.LineBasicMaterial({ color: '#4de3ff', transparent: true, opacity: 0.95, blending: THREE.AdditiveBlending }));
      this.root.add(line);
      // Glow pass with slightly shifted duplicate is unnecessary; add points at ends.
      const dotGeo = new THREE.BufferGeometry().setFromPoints([pts[0], pts[pts.length - 1]]);
      const dots = new THREE.Points(
        dotGeo,
        new THREE.PointsMaterial({ color: '#9df4ff', size: 0.055, transparent: true, opacity: 0.9, blending: THREE.AdditiveBlending, depthWrite: false })
      );
      this.root.add(dots);
      const firstLabel = makeLabelSprite('T−90s', '#8fdcff');
      firstLabel.position.copy(pts[0]).add(new THREE.Vector3(0.14, 0.12, 0));
      firstLabel.scale.set(0.26, 0.065, 1);
      this.root.add(firstLabel);
    }

    // Velocity direction indicator along +z.
    const vArrow = new THREE.ArrowHelper(new THREE.Vector3(0, 0, 1), new THREE.Vector3(0, 0, -0.55), 0.34, 0x9d7bff, 0.1, 0.06);
    this.root.add(vArrow);
    const vLabel = makeLabelSprite('v_rel', '#c4b0ff');
    vLabel.position.set(0.16, -0.05, 0.2);
    vLabel.scale.set(0.26, 0.065, 1);
    this.root.add(vLabel);
  }

  _animate() {
    requestAnimationFrame(() => this._animate());
    this._resize();
    const dt = Math.min(0.05, this.clock.getDelta());
    if (this._hasDetail && !this.dragging) {
      this.rotY += dt * 0.06;
    }
    this.root.rotation.set(this.rotX, this.rotY, 0, 'YXZ');
    const dist = 2.85 * this.zoom;
    const dir = new THREE.Vector3(0.55, -0.7, 0.62).normalize().multiplyScalar(dist);
    this.camera.position.copy(dir);
    this.camera.lookAt(0, 0, 0);
    this.renderer.render(this.scene, this.camera);
  }
}
