// Mode caché de l'avatar 3D : petit dragon original à piloter à la 3e personne, flammes purement visuelles.
// Chargé par avatar.html seulement à l'activation ; ne lit ni ne modifie aucune donnée ni lésion. Unités : mm.
const VS = `attribute float aLife; uniform float uScale, uSize; varying float vLife;
void main() { vLife = aLife; vec4 mv = modelViewMatrix * vec4(position, 1.0); gl_Position = projectionMatrix * mv;
  gl_PointSize = aLife >= 1.0 ? 0.0 : uSize * (0.3 + 1.7 * aLife) * uScale / -mv.z; }`;
const FS = `varying float vLife;
void main() { float d = length(gl_PointCoord - 0.5) * 2.0; if (d > 1.0 || vLife >= 1.0) discard;
  gl_FragColor = vec4(mix(vec3(1.0, 0.9, 0.35), vec3(1.0, 0.12, 0.0), vLife), 0.5 * (1.0 - d * d) * (1.0 - vLife)); }`;
const N = 400;  // réserve fixe de particules : aucune allocation par image

// Modèle facultatif de l'utilisateur (/dragon.stl, STL binaire, jamais livré avec l'appli) : tête vers -y, z en haut.
// Un STL n'a pas de couleurs : elles sont peintes par zones, réglées sur ce modèle (unités du fichier, dx = écart à l'axe).
const MID = 134.5, CELL = 1.1;
function paint(dx, y, z, ny, nz) {
  const a = Math.abs(dx), eye = Math.hypot((a - 12) / 8, (z - 119) / 8);
  if (y < 70 && eye < 1 && ny < -0.3) return eye < 0.55 ? 0x1c1030 : 0xf4f0e6;
  if (z > 134 && a > 7) return 0xffc933;                                        // cornes
  if (a < 8 && ((y > 80 && z > 82) || z > 142)) return 0xff8c1a;                // crête
  const back = y < 130 ? 63 : y < 175 ? 63 - (y - 130) * 0.65 : 34 - (y - 175) * 0.4;
  if (y > 88 && y < 200 && a < 6 && z > back && nz > -0.2) return 0xff8c1a;     // épines du dos
  if (y > 195 && z < 40) return 0xff8c1a;                                       // pointe de la queue
  if (a < 15 && z > 15 && z < 100 && y < 125 && (ny < -0.45 || nz < -0.6)) return 0xf3d27a;  // poitrail et ventre
  return 0x7a3fc4;
}

// STL binaire -> triangles allégés (sommets regroupés par case de CELL), répartis en corps et deux ailes
export function readStl(buf) {
  const d = new DataView(buf), n = buf.byteLength >= 84 ? d.getUint32(80, true) : 0;
  if (!n || buf.byteLength !== 84 + 50 * n) throw new Error("STL binaire attendu");
  const ids = new Map(), pts = [], parts = [[], [], []], id = new Array(3);
  for (let t = 0; t < n; t++) {
    for (let k = 0; k < 3; k++) {
      const o = 96 + 50 * t + 12 * k, x = d.getFloat32(o, true), y = d.getFloat32(o + 4, true), z = d.getFloat32(o + 8, true);
      const key = `${Math.round(x / CELL)},${Math.round(y / CELL)},${Math.round(z / CELL)}`;
      let i = ids.get(key);
      if (i === undefined) { ids.set(key, i = pts.length); pts.push([x, y, z]); }
      id[k] = i;
    }
    const [a, b, c] = id;
    if (a === b || b === c || a === c) continue;
    const dx = (pts[a][0] + pts[b][0] + pts[c][0]) / 3 - MID, y = (pts[a][1] + pts[b][1] + pts[c][1]) / 3, z = (pts[a][2] + pts[b][2] + pts[c][2]) / 3;
    const wing = Math.abs(dx) > 23 && z > 55 && z < 104 && y > 50 && y < 102;
    parts[wing ? (dx > 0 ? 1 : 2) : 0].push(a, b, c);
  }
  return { pts, parts };
}

export class Dragon {
  constructor(THREE, { camera, size, host, cv }) {
    const V = THREE.Vector3, L = Math.max(60, Math.min(220, Math.max(size.x, size.y, size.z) / 12)), u = L / 10;
    Object.assign(this, { THREE, camera, L, t: 0, firing: 0, keys: new Set(), vel: new V(), bank: 0, yawD: camera.rotation.y + Math.PI, pitchD: 0 });
    this.scene = new THREE.Scene();
    const sun = new THREE.DirectionalLight(0xffffff, 2); sun.position.set(1, 2, 1.5);
    this.scene.add(new THREE.HemisphereLight(0xffffff, 0x302040, 2), sun);
    const mat = c => new THREE.MeshLambertMaterial({ color: c, side: THREE.DoubleSide });
    const purple = mat(0x7a3fc4), cream = mat(0xf3e2b0), ivory = mat(0xfff4dc), orange = mat(0xff8c1a), gold = mat(0xffc933), dark = mat(0x111111);
    const ball = (m, r, x, y, z, sx = 1, sy = 1, sz = 1) => { const o = new THREE.Mesh(new THREE.SphereGeometry(r, 16, 12), m); o.position.set(x, y, z); o.scale.set(sx, sy, sz); return o; };
    const cone = (m, r, h, x, y, z, rx) => { const o = new THREE.Mesh(new THREE.ConeGeometry(r, h, 10), m); o.position.set(x, y, z); o.rotation.x = rx; return o; };
    // modèle tourné vers +Z : corps, ventre, tête, museau, yeux, cornes, crête, pattes
    const g = this.dragon = new THREE.Group();
    g.add(ball(purple, 1.5 * u, 0, 0, 0, 1, 0.9, 1.5), ball(cream, 1.2 * u, 0, -0.45 * u, 0.3 * u, 0.9, 0.7, 1.4),
          ball(purple, 1.1 * u, 0, 1.3 * u, 2.6 * u), ball(purple, 0.7 * u, 0, 1.0 * u, 3.6 * u, 1, 0.8, 1.3),
          ball(ivory, 0.28 * u, 0.5 * u, 1.65 * u, 3.3 * u), ball(ivory, 0.28 * u, -0.5 * u, 1.65 * u, 3.3 * u),
          ball(dark, 0.14 * u, 0.6 * u, 1.7 * u, 3.5 * u), ball(dark, 0.14 * u, -0.6 * u, 1.7 * u, 3.5 * u));
    for (const s of [1, -1]) {
      const h = cone(gold, 0.25 * u, 1.4 * u, s * 0.45 * u, 2.3 * u, 2.1 * u, -1.0); h.rotation.z = -s * 0.3; g.add(h);
      for (const z of [1, -1]) g.add(ball(purple, 0.4 * u, s * 0.9 * u, -1.1 * u, z * 0.9 * u, 0.8, 1, 1.3));
    }
    for (let i = 0; i < 5; i++) g.add(cone(orange, 0.22 * u, 0.6 * u, 0, (1.9 - 0.25 * i) * u, (1.8 - 0.8 * i) * u, -0.6));
    // ailes : membrane plate articulée à l'épaule
    const shape = new THREE.Shape([[0, 0], [3, 1.2], [5, 0.6], [4, -0.4], [2.8, -1.4], [1.5, -0.8], [0.4, -1.4]].map(([x, y]) => new THREE.Vector2(x * u, y * u)));
    this.wings = [1, -1].map(s => {
      const pivot = new THREE.Group(), w = new THREE.Mesh(new THREE.ShapeGeometry(shape), orange);
      w.rotation.x = -Math.PI / 2; w.scale.x = s; pivot.position.set(s * 0.8 * u, 0.9 * u, 0.6 * u); pivot.add(w); g.add(pivot);
      return [pivot, s];
    });
    // queue : segments emboîtés qui ondulent, pointe en flèche
    this.tail = []; let parent = g;
    for (let i = 0; i < 6; i++) {
      const seg = new THREE.Group(); seg.position.z = i ? -0.8 * u : -2.0 * u;
      seg.add(ball(purple, (0.55 - 0.07 * i) * u, 0, 0, -0.4 * u)); parent.add(seg); this.tail.push(seg); parent = seg;
    }
    parent.add(cone(orange, 0.5 * u, 1.2 * u, 0, 0, -1.2 * u, -Math.PI / 2));
    this.mouth = new V(0, 0.9 * u, 4.5 * u);
    this.scene.add(g);
    this.loadModel(u);
    // apparition devant la caméra, à quelques longueurs
    g.position.copy(camera.position).addScaledVector(new V(0, 0, -1).applyQuaternion(camera.quaternion), 3.5 * L);
    // flammes : points additifs qui grandissent et virent du jaune au rouge
    this.p = { pos: new Float32Array(3 * N), vel: new Float32Array(3 * N), life: new Float32Array(N).fill(1), next: 0, acc: 0 };
    const geo = new THREE.BufferGeometry();
    geo.setAttribute("position", new THREE.BufferAttribute(this.p.pos, 3)); geo.setAttribute("aLife", new THREE.BufferAttribute(this.p.life, 1));
    this.flameU = { uScale: { value: 1 }, uSize: { value: 0.4 * L } };
    this.flames = new THREE.Points(geo, new THREE.ShaderMaterial({ vertexShader: VS, fragmentShader: FS, uniforms: this.flameU,
      transparent: true, depthWrite: false, blending: THREE.AdditiveBlending }));
    this.flames.frustumCulled = false; this.flames.renderOrder = 1; this.scene.add(this.flames);
    // commandes propres au mode : C descendre (comme Ctrl gauche, lu par la page), F flammes, clic gauche maintenu flammes
    const KEYS = ["KeyC", "KeyF"];
    this.on = [
      [window, "keydown", e => { if (KEYS.includes(e.code) && !e.ctrlKey && !e.metaKey && !e.altKey) { e.preventDefault(); this.keys.add(e.code); } }],
      [window, "keyup", e => this.keys.delete(e.code)],
      [window, "blur", () => { this.keys.clear(); this.firing = 0; }],
      [cv, "pointerdown", e => { if (e.button === 0) this.firing = 1; }],
      [cv, "pointerup", () => { this.firing = 0; }], [cv, "pointercancel", () => { this.firing = 0; }]];
    for (const [t, ev, f] of this.on) t.addEventListener(ev, f);
    this.help = document.createElement("div");
    this.help.setAttribute("role", "status");
    this.help.style.cssText = "position:absolute;left:8px;bottom:28px;max-width:min(70%,520px);padding:6px 10px;border-radius:8px;background:var(--surface);border:1px solid var(--line);font-size:12px";
    host.append(this.help);
    setTimeout(() => { this.help.textContent = "Mode dragon : Z Q S D ou flèches pour voler, glisser pour orienter, Espace monter, Ctrl gauche ou C descendre, Maj accélérer, clic maintenu ou F pour cracher du feu. Retaper le code pour quitter."; }, 50);
  }

  // remplace le dragon dessiné ici par le modèle de l'utilisateur, s'il existe ; sinon (ou illisible) rien ne change
  async loadModel(u) {
    let model;
    try {
      const r = await fetch("/dragon.stl");
      if (!r.ok) return;
      model = readStl(await r.arrayBuffer());
    } catch (e) { console.warn("dragon.stl ignoré :", e.message); return; }
    if (this.stopped) return;
    const { THREE, dragon: g } = this, V = THREE.Vector3, k = 11 * u / 196, color = new THREE.Color();
    // fichier (x, y, z) -> dragon (x, z, -y) : rotation propre, tête vers +Z
    const at = (x, y, z) => new V((x - MID) * k, (z - 65) * k, (110 - y) * k);
    const mesh = (tris, pivot) => {
      const pos = new Float32Array(3 * tris.length), col = new Float32Array(3 * tris.length), index = [], seen = new Map();
      for (const i of tris) {
        let j = seen.get(i);
        if (j === undefined) { seen.set(i, j = seen.size); at(...model.pts[i]).sub(pivot).toArray(pos, 3 * j); }
        index.push(j);
      }
      const geo = new THREE.BufferGeometry();
      geo.setAttribute("position", new THREE.BufferAttribute(pos.slice(0, 3 * seen.size), 3));
      geo.setIndex(index); geo.computeVertexNormals();
      const nor = geo.attributes.normal;
      for (const [i, j] of seen) {
        const [x, y, z] = model.pts[i];
        color.set(pivot.lengthSq() ? 0xff8c1a : paint(x - MID, y, z, -nor.getZ(j), nor.getY(j))).toArray(col, 3 * j);
      }
      geo.setAttribute("color", new THREE.BufferAttribute(col.slice(0, 3 * seen.size), 3));
      return new THREE.Mesh(geo, new THREE.MeshLambertMaterial({ vertexColors: true, side: THREE.DoubleSide }));
    };
    g.traverse(o => { o.geometry?.dispose(); o.material?.dispose(); });
    g.clear();
    g.add(mesh(model.parts[0], new V()));
    this.wings = [1, -1].map((s, n) => {
      const pivot = new THREE.Group(), root = at(MID + s * 23, 76, 80);
      pivot.position.copy(root); pivot.add(mesh(model.parts[n + 1], root)); g.add(pivot);
      return [pivot, s];
    });
    this.tail = [];
    this.mouth = at(MID, 32, 105);
  }

  update(dt, held, hold, speed) {
    const { THREE, camera, dragon: g, L } = this, V = THREE.Vector3, k = c => held.has(c) || this.keys.has(c);
    this.t += dt;
    const f = (k("KeyW") || k("ArrowUp")) - (k("KeyS") || k("ArrowDown")) + hold, r = (k("KeyD") || k("ArrowRight")) - (k("KeyA") || k("ArrowLeft"));
    const up = k("Space") - (k("KeyC") || k("ControlLeft")), boost = k("ShiftLeft") || k("ShiftRight") ? 2.5 : 1;
    const fw = new V(0, 0, -1).applyQuaternion(camera.quaternion), rt = new V(1, 0, 0).applyQuaternion(camera.quaternion);
    const want = fw.clone().multiplyScalar(f).addScaledVector(rt, r).add(new V(0, up, 0));
    if (want.lengthSq() > 1) want.normalize();
    this.vel.lerp(want.multiplyScalar(speed * boost), 1 - Math.exp(-4 * dt));
    g.position.addScaledVector(this.vel, dt);
    // cap vers le déplacement, inclinaison dans les virages
    const s = this.vel.length(), ease = 1 - Math.exp(-5 * dt);
    let dYaw = 0;
    if (s > 0.1 * speed) {
      const d = this.vel.clone().divideScalar(s);
      dYaw = Math.atan2(Math.sin(Math.atan2(d.x, d.z) - this.yawD), Math.cos(Math.atan2(d.x, d.z) - this.yawD)) * ease;
      this.yawD += dYaw; this.pitchD += (-Math.asin(d.y) * 0.7 - this.pitchD) * ease;
    } else this.pitchD *= 1 - ease;
    this.bank += (Math.max(-0.8, Math.min(0.8, -dYaw / Math.max(dt, 1e-3) * 0.25)) - this.bank) * ease;
    g.rotation.set(this.pitchD, this.yawD, this.bank, "YXZ");
    const flap = this.t * (s > 0.1 * speed ? 12 : 6);
    for (const [w, sd] of this.wings) w.rotation.z = sd * (0.15 + 0.55 * Math.sin(flap));
    this.tail.forEach((seg, i) => { seg.rotation.y = 0.25 * Math.sin(this.t * 3 - i * 0.7); seg.rotation.x = 0.05 * i; });
    // caméra derrière et au-dessus, avec lissage (aucune secousse)
    const target = g.position.clone().addScaledVector(fw, -3.2 * L).addScaledVector(new V(0, 1, 0).applyQuaternion(camera.quaternion), 0.9 * L);
    camera.position.lerp(target, 1 - Math.exp(-6 * dt));
    // flammes
    const p = this.p, dir = new V(0, 0, 1).applyQuaternion(g.quaternion);
    g.updateMatrixWorld(true);
    const mouth = g.localToWorld(this.mouth.clone());
    p.acc += (this.firing || k("KeyF")) ? 260 * dt : 0;
    for (; p.acc >= 1; p.acc--) {
      const i = p.next; p.next = (i + 1) % N; p.life[i] = 0;
      for (let a = 0; a < 3; a++) {
        p.pos[3 * i + a] = mouth.getComponent(a);
        p.vel[3 * i + a] = dir.getComponent(a) * 8 * L + this.vel.getComponent(a) + (Math.random() - 0.5) * 2 * L;
      }
    }
    for (let i = 0; i < N; i++) {
      if (p.life[i] >= 1) continue;
      p.life[i] = Math.min(1, p.life[i] + dt / 0.6);
      for (let a = 0; a < 3; a++) p.pos[3 * i + a] += p.vel[3 * i + a] * dt;
    }
    this.flames.geometry.attributes.position.needsUpdate = this.flames.geometry.attributes.aLife.needsUpdate = true;
  }

  // seconde passe après le volume : toujours par-dessus, profondeur propre au dragon et aux flammes
  draw(renderer) {
    this.flameU.uScale.value = renderer.getDrawingBufferSize(new this.THREE.Vector2()).y / (2 * Math.tan(this.THREE.MathUtils.degToRad(this.camera.fov / 2)));
    renderer.autoClear = false; renderer.clearDepth(); renderer.render(this.scene, this.camera); renderer.autoClear = true;
  }

  stop() {
    this.stopped = true;
    for (const [t, ev, f] of this.on) t.removeEventListener(ev, f);
    this.help.remove();
    this.scene.traverse(o => { o.geometry?.dispose(); o.material?.dispose(); });
  }
}
