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
    const mat = (c, map = null) => new THREE.MeshLambertMaterial({ color: c, map, side: THREE.DoubleSide });
    const teal = mat(0x1f9e8f), deep = mat(0x14665e), sand = mat(0xf2e6c2), rose = mat(0xd6455a), ivory = mat(0xfff4dc), dark = mat(0x111111), throat = mat(0x7a1420);
    // textures peintes à la volée (aucun fichier image) : taches de la peau, plaques du ventre, iris fendu
    let seed = 7;
    const rnd = () => (seed = seed * 16807 % 2147483647) / 2147483647;  // tirage reproductible : mêmes taches à chaque activation
    const tex = (w, h, draw) => { const can = document.createElement("canvas"); can.width = w; can.height = h; draw(can.getContext("2d")); const t = new THREE.CanvasTexture(can); t.colorSpace = THREE.SRGBColorSpace; return t; };
    const disc = (c, color, x, y, rx, ry = rx, a = 0) => { c.fillStyle = color; c.beginPath(); c.ellipse(x, y, rx, ry, a, 0, 7); c.fill(); };
    const skin = mat(0xffffff, tex(256, 128, c => {  // taches loin des pôles des boules, recopiées aux bords : ni pincement ni couture
      c.fillStyle = "#1f9e8f"; c.fillRect(0, 0, 256, 128);
      for (let i = 0; i < 40; i++) {
        const x = rnd() * 256, y = 30 + rnd() * 68, rx = 4 + rnd() * 7, ry = 3 + rnd() * 5, a = rnd() * 3;
        for (const dx of [-256, 0, 256]) disc(c, "#14665e", x + dx, y, rx, ry, a);
      }
    }));
    const plates = mat(0xffffff, tex(8, 64, c => { c.fillStyle = "#f2e6c2"; c.fillRect(0, 0, 8, 64); c.fillStyle = "#c9b98a"; for (let y = 4; y < 64; y += 8) c.fillRect(0, y, 8, 2); }));
    const iris = mat(0xffffff, tex(128, 64, c => {  // l'iris regarde vers +Z de la boule (u = 0,25)
      c.fillStyle = "#fff4dc"; c.fillRect(0, 0, 128, 64);
      disc(c, "#e0a11b", 32, 32, 13); disc(c, "#111", 32, 32, 3.5, 11); disc(c, "#fff", 36, 27, 2.5);
    }));
    // briques, cotes en u : boule étirée, cône, articulation (groupe pivot), membrane plate (x, z) et son os
    const ball = (m, r, x, y, z, sx = 1, sy = 1, sz = 1) => { const o = new THREE.Mesh(new THREE.SphereGeometry(r * u, 16, 12), m); o.position.set(x * u, y * u, z * u); o.scale.set(sx, sy, sz); return o; };
    const cone = (m, r, h, x, y, z, rx, rz = 0, sx = 1) => { const o = new THREE.Mesh(new THREE.ConeGeometry(r * u, h * u, 10), m); o.position.set(x * u, y * u, z * u); o.rotation.set(rx, 0, rz); o.scale.x = sx; return o; };
    const along = o => { o.geometry.rotateX(Math.PI / 2); return o; };  // pôles de la boule sur l'axe tête-queue
    const joint = (parent, x, y, z, ...kids) => { const o = new THREE.Group(); o.position.set(x * u, y * u, z * u); o.add(...kids); parent.add(o); return o; };
    const flat = pts => { const geo = new THREE.ShapeGeometry(new THREE.Shape(pts.map(([x, z]) => new THREE.Vector2(x * u, z * u)))); geo.rotateX(Math.PI / 2); return new THREE.Mesh(geo, rose); };
    const bone = (x0, z0, x1, z1) => {
      const d = new V(x1 - x0, 0, z1 - z0), o = new THREE.Mesh(new THREE.CylinderGeometry(0.04 * u, 0.08 * u, d.length() * u, 6), deep);
      o.position.set((x0 + x1) / 2 * u, 0, (z0 + z1) / 2 * u); o.quaternion.setFromUnitVectors(new V(0, 1, 0), d.normalize()); return o;
    };
    // dragon original tourné vers +Z : corps, ventre, épines du dos, cou, tête (museau, mâchoire, naseaux, cornes, ouïes)
    const g = this.dragon = new THREE.Group();
    g.add(along(ball(skin, 1.5, 0, 0, 0, 0.95, 0.9, 1.6)), along(ball(plates, 1.25, 0, -0.55, 0.2, 0.85, 0.75, 1.5)));
    for (const z of [1, 0.2, -0.6, -1.4]) g.add(cone(rose, 0.3, 0.8, 0, 1.35 * Math.sqrt(1 - (z / 2.4) ** 2) + 0.2, z, -0.5, 0, 0.3));
    const neck = joint(g, 0, 0.5, 1.6, ball(skin, 0.8, 0, 0.3, 0.4), ball(skin, 0.68, 0, 0.95, 0.9), cone(rose, 0.25, 0.7, 0, 1.3, 0.25, -0.9, 0, 0.3));
    const head = joint(neck, 0, 1.6, 1.45, ball(skin, 0.95, 0, 0, 0, 1, 0.9, 1.1), ball(skin, 0.6, 0, -0.05, 1.1, 0.95, 0.6, 1.4), ball(throat, 0.3, 0, -0.25, 0.9));
    const jaw = joint(head, 0, -0.3, 0.3, ball(sand, 0.5, 0, -0.05, 0.75, 0.9, 0.4, 1.4));
    // yeux : la paupière est une demi-sphère qui bascule devant l'œil (repère de l'œil : +Z vers l'extérieur)
    this.lids = [1, -1].map(s => {
      const dir = new V(s * 0.55, 0.35, 0.6), eye = joint(head, dir.x, dir.y, dir.z, ball(iris, 0.27, 0, 0, 0));
      eye.quaternion.setFromUnitVectors(new V(0, 0, 1), dir.normalize());
      const lid = new THREE.Mesh(new THREE.SphereGeometry(0.32 * u, 12, 6, 0, 2 * Math.PI, 0, Math.PI / 2), teal), gill = ball(rose, 0.45, s * 0.85, 0, -0.35, 0.12, 0.7, 1);
      eye.add(lid); gill.rotation.y = -s * 0.6;
      head.add(cone(ivory, 0.22, 1.5, s * 0.45, 0.9, -0.6, -1.1, -s * 0.25), gill, ball(dark, 0.07, s * 0.2, 0.17, 1.68));
      return lid;
    });
    // ailes en deux volets : épaule (battement, flèche en vol) puis coude ; le côté gauche est le miroir du droit
    this.wings = [1, -1].map(s => {
      const sh = joint(g, s * 0.9, 0.95, 0.5, flat([[0, 0.3], [2.2, 0.7], [2.2, -1.9], [1.1, -1.2], [0, -1.5]]), bone(0, 0.3, 2.2, 0.7));
      const el = joint(sh, 2.2, 0, 0, flat([[0, 0.7], [3, 0.3], [2, -0.5], [2.2, -1.8], [1, -1.2], [0, -1.9]]), bone(0, 0.7, 3, 0.3), bone(0, 0.7, 2.2, -1.8), bone(0, 0.7, 0, -1.9));
      sh.scale.x = s;
      return [sh, s, el];
    });
    // pattes : hanche puis genou, pied griffu ; f = 1 à l'avant (plus petites), -1 à l'arrière
    this.legs = [[1, 1], [-1, 1], [1, -1], [-1, -1]].map(([s, f]) => {
      const hip = joint(g, s * (f > 0 ? 0.8 : 0.95), f > 0 ? -0.75 : -0.6, f * 1.1, ball(skin, 0.45, 0, -0.35, 0, 0.8, 1.3, 0.9));
      const knee = joint(hip, 0, -0.8, 0, ball(teal, 0.3, 0, -0.35, 0, 0.8, 1.4, 0.8), ball(teal, 0.3, 0, -0.75, 0.2, 0.9, 0.5, 1.4),
                         ...[-0.15, 0, 0.15].map(x => cone(ivory, 0.07, 0.3, x, -0.8, 0.65, Math.PI / 2)));
      if (f > 0) hip.scale.setScalar(0.8);
      return [hip, knee, f];
    });
    // queue : segments emboîtés qui ondulent, petites épines, nageoire au bout
    this.tail = []; let parent = g;
    for (let i = 0; i < 6; i++) {
      parent = joint(parent, 0, 0, i ? -0.8 : -2, ball(skin, 0.6 - 0.07 * i, 0, 0, -0.4));
      if (i < 4) parent.add(cone(rose, 0.2, 0.5, 0, 0.55 - 0.07 * i, -0.4, -0.5, 0, 0.3));
      this.tail.push(parent);
    }
    parent.add(ball(rose, 0.7, 0, 0, -1.1, 0.1, 0.9, 1.3));
    Object.assign(this, { neck, head, jaw, mouthIn: head, mouth: new V(0, -0.3 * u, 1.8 * u), fire: 0, phase: 0, blinkAt: 2 });  // gueule dans le repère de la tête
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
      [cv, "pointerdown", e => { if (e.button === 0) { this.firing = 1; this.burst = this.t + 1; } }],  // appui bref (tactile) : 1 s de flammes quand même
      [cv, "pointerup", () => { this.firing = 0; }], [cv, "pointercancel", () => { this.firing = 0; }]];
    for (const [t, ev, f] of this.on) t.addEventListener(ev, f);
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
    g.traverse(o => { o.geometry?.dispose(); o.material?.map?.dispose(); o.material?.dispose(); });
    g.clear();
    g.add(mesh(model.parts[0], new V()));
    this.wings = [1, -1].map((s, n) => {
      const pivot = new THREE.Group(), root = at(MID + s * 23, 76, 80);
      pivot.position.copy(root); pivot.add(mesh(model.parts[n + 1], root)); g.add(pivot);
      return [pivot, s];
    });
    this.tail = this.legs = this.lids = [];  // le modèle déposé n'a ni pattes ni paupières articulées
    this.mouthIn = g; this.mouth = at(MID, 32, 105);
  }

  update(dt, held, hold, speed, joy = [0, 0]) {  // joy : joystick tactile [droite, haut]
    const { THREE, camera, dragon: g, L } = this, V = THREE.Vector3, k = c => held.has(c) || this.keys.has(c);
    this.t += dt;
    const f = (k("KeyW") || k("ArrowUp")) - (k("KeyS") || k("ArrowDown")) + hold + joy[1], r = (k("KeyD") || k("ArrowRight")) - (k("KeyA") || k("ArrowLeft")) + joy[0];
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
    // ailes (le bout suit avec retard), pattes ramenées en vol et pédalant sur place, gueule et cou pendant le feu
    const flap = this.phase += dt * (s > 0.1 * speed ? 12 : 6), fly = Math.min(1, s / speed);
    for (const [w, sd, el] of this.wings) {
      w.rotation.z = sd * (0.15 + 0.55 * Math.sin(flap));
      if (el) { w.rotation.y = sd * 0.3 * fly; el.rotation.z = 0.5 * Math.sin(flap - 1) - 0.1; }
    }
    this.legs.forEach(([hip, knee, f], i) => {
      const sw = 0.2 * Math.sin(flap / 2 + i * 1.7) * (1 - 0.6 * fly);
      hip.rotation.x = 0.15 + (f > 0 ? 0.75 : 1.05) * fly + sw;
      knee.rotation.x = -0.5 + (f > 0 ? -1.1 : 0.65) * fly - sw;
    });
    const firing = this.firing || this.t < this.burst || k("KeyF");
    this.fire += (firing - this.fire) * (1 - Math.exp(-12 * dt));
    this.jaw.rotation.x = 0.6 * this.fire; this.head.rotation.x = -0.25 * this.fire;
    this.neck.rotation.x = 0.2 * this.fire + 0.04 * Math.sin(this.t * 2);
    const b = this.t - this.blinkAt;  // clignement de 0,18 s toutes les 2 à 6 s ; yeux plissés pendant le feu
    if (b > 0.18) this.blinkAt = this.t + 2 + 4 * Math.random();
    const shut = Math.max(b > 0 && b < 0.18 ? Math.sin(Math.PI * b / 0.18) : 0, 0.45 * this.fire);
    for (const lid of this.lids) lid.rotation.x = -0.9 + 2.47 * shut;
    this.tail.forEach((seg, i) => { seg.rotation.y = 0.25 * Math.sin(this.t * 3 - i * 0.7); seg.rotation.x = 0.05 * i; });
    // caméra derrière et au-dessus, avec lissage (aucune secousse)
    const target = g.position.clone().addScaledVector(fw, -3.2 * L).addScaledVector(new V(0, 1, 0).applyQuaternion(camera.quaternion), 0.9 * L);
    camera.position.lerp(target, 1 - Math.exp(-6 * dt));
    // flammes
    const p = this.p, dir = new V(0, 0, 1).applyQuaternion(g.quaternion);
    g.updateMatrixWorld(true);
    const mouth = this.mouthIn.localToWorld(this.mouth.clone());
    p.acc += firing ? 260 * dt : 0;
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
    this.scene.traverse(o => { o.geometry?.dispose(); o.material?.map?.dispose(); o.material?.dispose(); });
  }
}
