/**
 * MetaBioFab Fluent 480 / 780 (D28) / 1080 — Procedural Articulated Three.js Engine
 * Zero private model dependencies; only the articulated procedural model is loaded.
 */

import * as THREE from "three";
import { OrbitControls } from "three/addons/controls/OrbitControls.js";

export const CAMERA_PRESETS = {
  overview: {
    id: "overview",
    label_zh: "全岛全景",
    label_en: "Island Overview",
    pos: [-0.08, 2.72, 4.82],
    target: [-0.08, 0.98, -0.08],
  },
  fluent_deck: {
    id: "fluent_deck",
    label_zh: "Fluent 780 机内特写",
    label_en: "Fluent 780 Deck",
    pos: [-3.42, 1.48, 0.34],
    target: [-1.42, 1.12, -0.02],
  },
  oem_wells: {
    id: "oem_wells",
    label_zh: "孔位近景",
    label_en: "Dispense wells",
    pos: [-1.728, 1.252, .276],
    target: [-1.46, .953, .095],
  },
  arm_reader: {
    id: "arm_reader",
    label_zh: "机械臂+转向台+酶标仪",
    label_en: "Arm + Turntable + Reader",
    pos: [1.45, 2.13, 1.68],
    target: [-.06, 1.12, .016],
  },
  centrifuge_xpeel: {
    id: "centrifuge_xpeel",
    label_zh: "离心机与揭膜区",
    label_en: "Centrifuge & XPeel",
    pos: [2.35, 1.82, 1.68],
    target: [1.38, 1.02, 0.02],
  },
  top_topology: {
    id: "top_topology",
    label_zh: "顶视拓扑",
    label_en: "Top Topology",
    pos: [-0.08, 4.85, 0.02],
    target: [-0.08, 0.92, -0.10],
  },
};

// 2D screen-space-only pixel offsets to avoid HTML pin overlaps without ever mutating 3D world anchor coordinates
const LABEL_SCREEN_OFFSET_PX = {
  "27/4": { dx: -26, dy: -6 },
  "33/4": { dx: -16, dy: 14 },
  "33/5": { dx: 18, dy: -16 },
  "3-1": { dx: 14, dy: -16 },
  "4-1": { dx: 18, dy: 12 },
  turntable: { dx: 0, dy: -6 },
  reader: { dx: 0, dy: -8 },
  centrifuge: { dx: 0, dy: -8 },
  xpeel: { dx: 0, dy: -6 },
};

// World coordinates (meters) of key stations on the D28 Unified 780 Island (table top y = 0.88)
export const STATION_COORDS = {
  fluent: { x: -1.25, y: 1.69, z: 0, label: "Fluent 780" },
  hans: { x: -0.35, y: 1.54, z: 0.26, label: "HANSROBOT" },
  waste_chute: { label: "废料口" },
  "27/4": { x: -1.52, y: 0.98, z: -0.25, label: "27/4 Tip Rack" },
  "33/4": { x: -1.24, y: 0.96, z: -0.18, label: "33/4 Assay Plate" },
  "33/5": { x: -1.24, y: 0.98, z: -0.34, label: "33/5 12-Trough" },
  "3-1": { x: -0.78, y: 1.12, z: -0.10, label: "3-1 Handover (Pos 11)" },
  "4-1": { x: -0.78, y: 1.12, z: -0.28, label: "4-1 Return (Pos 16)" },
  // Plate centres on the modelled nests. The handoff is on the extended tray.
  turntable: { x: .05, y: 1.0225, z: -.32, label: "Turntable 90°" },
  reader: { x: .72, y: 1.0155, z: -.14, label: "Infinite 200 PRO" },
  centrifuge: { x: 1.42, y: 1.06, z: -0.32, label: "Hettich" },
  xpeel: { x: 1.42, y: 1.01, z: 0.34, label: "Brooks XPeel" },
};

// Both the gripper and the plate use the same tray datum as the visible mesh.
export function readerTraySeat(open) {
  const { x, y, z } = STATION_COORDS.reader;
  return { x, y, z: lerp(-.38, z, open) };
}

const DECK_LABELS = ["27/4", "33/4", "33/5", "3-1", "4-1"];
const ISLAND_LABELS = ["fluent", "hans", "turntable", "reader", "centrifuge", "xpeel"];
export function labelsForPreset(id) {
  if (id === "fluent_deck" || id === "fluent") return DECK_LABELS;
  if (id === "oem_wells") return ["27/4", "33/4", "33/5"];
  if (id === "arm_reader") return ["hans", "turntable", "reader"];
  if (id === "centrifuge_xpeel") return ["centrifuge", "xpeel"];
  return ISLAND_LABELS;
}

function clamp(v, lo, hi) {
  return Math.max(lo, Math.min(hi, v));
}

function lerp(a, b, t) {
  return a + (b - a) * clamp(t, 0, 1);
}

function smoothstep(t) {
  const x = clamp(t, 0, 1);
  return x * x * (3 - 2 * x);
}

// OEM is Z-up in millimetres. Three.js is Y-up in metres. All mounts are rigid.
function deckPoint([x, y, z]) {
  return new THREE.Vector3(x / 1000, z / 1000, -y / 1000);
}

function mountFluent(group) {
  group.rotation.set(0, -Math.PI / 2, 0);
  group.position.set(-1.60, .90, -.782);
  group.updateMatrixWorld(true);
}

export class D28IslandEngine {
  constructor(canvas, labelsLayer, options = {}) {
    this.canvas = canvas;
    this.labelsLayer = labelsLayer;
    this.options = options;
    this.family = options.family;
    this.deckStations = options.deckStations;
    this.model = options.model || "780";
    this.chassis = new Map();
    this.cameraLocked = false;
    this.activePreset = "overview";
    this.showLabels = true;
    this.showEnclosure = true;
    this.theme = "dark";
    this.webglReady = false;
    this._animFrame = null;

    // Animated kinematic state (deterministically tied to timelineTimeSec; zero autonomous drift when paused)
    this.state = {
      timelineTimeSec: 0,
      isPlaying: false,
      deckPose: {}, deckPlate: null,
      railX: -0.45,
      armTarget: { x: -0.45, y: 1.24, z: 0.12 },
      armHoldPlate: false,
      armSafePark: false,
      turntableAngle: 0,
      readerTrayOpen: 0,
      readerScanning: false,
      readerFault: false,
      centrifugeLidOpen: 0,
      centrifugeSpin: false,
      centrifugeGantryZ: 0,
      xpeelActive: false,
      platePos: { x: -0.78, y: 1.12, z: -0.10 },
      plateRotY: 0,
      activeStation: "3-1",
      activeDevice: "hans_arm_rail",
    };

    this._initRenderer();
    if (this.webglReady) {
      this._buildScene();
      this.setCameraPreset("overview", true);
      this._startLoop();
    } else {
      this._init2DFallback();
    }
  }

  _initRenderer() {
    try {
      this.renderer = new THREE.WebGLRenderer({
        canvas: this.canvas,
        antialias: true,
        alpha: true,
        powerPreference: "high-performance",
      });
      const gl = this.renderer.getContext();
      const info = gl.getExtension("WEBGL_debug_renderer_info");
      this.software = !!info && /SwiftShader|llvmpipe|software/i.test(gl.getParameter(info.UNMASKED_RENDERER_WEBGL));
      this.renderer.setPixelRatio(this.software ? 1 : Math.min(window.devicePixelRatio || 1, 2));
      this.renderer.shadowMap.enabled = !this.software;
      this.renderer.shadowMap.type = THREE.PCFSoftShadowMap;
      this.renderer.toneMapping = THREE.ACESFilmicToneMapping;
      this.renderer.toneMappingExposure = 1.12;

      this.scene = new THREE.Scene();
      this.camera = new THREE.PerspectiveCamera(40, 16 / 9, 0.05, 40);
      this.controls = new OrbitControls(this.camera, this.canvas);
      this.controls.enableDamping = true;
      this.controls.addEventListener("change", () => { this.dirty = true; this.viewChanged = true; });
      this.controls.addEventListener("start", () => { this._camLerp = null; this.userOrbited = true; });
      this.controls.dampingFactor = 0.07;
      this.controls.minDistance = 0.55;
      this.controls.maxDistance = 12;
      this.controls.maxPolarAngle = Math.PI * 0.49;

      this.webglReady = true;
      this._resize();
      // Resizing clears WebGL. Apply size changes in the next render, before drawing.
      this.viewportObserver = new ResizeObserver(() => { this.resizePending = true; });
      this.viewportObserver.observe(this.canvas.parentElement);
    } catch (err) {
      console.warn("WebGL unavailable, falling back to 2D schematic renderer:", err);
      this.webglReady = false;
    }
  }

  _resize() {
    if (!this.webglReady) return;
    const parent = this.canvas.parentElement;
    if (!parent) return;
    const w = Math.max(300, parent.clientWidth);
    const h = Math.max(240, parent.clientHeight);
    this.camera.aspect = w / h;
    this.camera.updateProjectionMatrix();
    this.renderer.setSize(w, h, false);
  }

  _buildScene() {
    // Studio lab lighting (balanced key + soft front fill so Fluent 780 & island details read crisply)
    const hemi = new THREE.HemisphereLight(0xeef6ff, 0x475569, 1.48);
    this.scene.add(hemi);

    const key = new THREE.DirectionalLight(0xffffff, 1.55);
    key.position.set(2.4, 4.8, 3.6);
    key.castShadow = true;
    key.shadow.mapSize.set(2048, 2048);
    key.shadow.camera.near = 0.5;
    key.shadow.camera.far = 14;
    const d = 3.5;
    key.shadow.camera.left = -d;
    key.shadow.camera.right = d;
    key.shadow.camera.top = d;
    key.shadow.camera.bottom = -d;
    key.shadow.bias = -0.0005;
    this.scene.add(key);

    const frontFill = new THREE.DirectionalLight(0xe0f2fe, 0.88);
    frontFill.position.set(-2.2, 2.4, 3.4);
    this.scene.add(frontFill);
    const deckFill = new THREE.PointLight(0xf0f9ff, 0.38, 1.65, 2);
    deckFill.position.set(-1.84, 1.57, 0.02);
    this.scene.add(deckFill);

    const rim = new THREE.DirectionalLight(0x38bdf8, 0.55);
    rim.position.set(-3.2, 2.2, -2.5);
    this.scene.add(rim);

    // Materials palette
    this.mats = {
      whiteChassis: new THREE.MeshStandardMaterial({ color: 0xf1f5f9, roughness: 0.32, metalness: 0.08 }),
      darkSlate: new THREE.MeshStandardMaterial({ color: 0x1e293b, roughness: 0.45, metalness: 0.35 }),
      aluminum: new THREE.MeshStandardMaterial({ color: 0xb0bfce, roughness: 0.31, metalness: 0.66 }),
      brushedSteel: new THREE.MeshStandardMaterial({ color: 0xcbd5e1, roughness: 0.22, metalness: 0.85 }),
      tecanTeal: new THREE.MeshStandardMaterial({ color: 0x0284c7, roughness: 0.35, metalness: 0.25 }),
      accentCyan: new THREE.MeshStandardMaterial({ color: 0x38bdf8, emissive: 0x0284c7, emissiveIntensity: 0.65, roughness: 0.2 }),
      glass: new THREE.MeshPhysicalMaterial({ color: 0xbae6fd, transparent: true, opacity: 0.14, roughness: 0.08, metalness: 0.05, depthWrite: false }),
      blackPlate: new THREE.MeshStandardMaterial({ color: 0x111827, roughness: 0.42, metalness: 0.12 }),
      ledNormal: new THREE.MeshStandardMaterial({ color: 0x10b981, emissive: 0x10b981, emissiveIntensity: 1.2 }),
      ledWarn: new THREE.MeshStandardMaterial({ color: 0xef4444, emissive: 0xef4444, emissiveIntensity: 1.6 }),
      inkBlue: new THREE.MeshStandardMaterial({ color: 0x1d4ed8, roughness: 0.15, metalness: 0.1 }),
      waterClear: new THREE.MeshStandardMaterial({ color: 0x7dd3fc, transparent: true, opacity: 0.55, roughness: 0.1 }),
      activeOemTip: new THREE.MeshStandardMaterial({ color: 0xffdc86, emissive: 0x694004, roughness: .3 }),
      tipPlastic: new THREE.MeshStandardMaterial({ color: 0xe2e8f0, transparent: true, opacity: 0.78, roughness: 0.2 }),
    };

    // Floor & subtle technical grid
    const floor = new THREE.Mesh(
      new THREE.PlaneGeometry(14, 14),
      new THREE.MeshStandardMaterial({ color: 0x0b1222, roughness: 0.88, metalness: 0.08 })
    );
    floor.rotation.x = -Math.PI / 2;
    floor.receiveShadow = true;
    this.floorMesh = floor;
    this.scene.add(floor);

    const grid = new THREE.GridHelper(10, 28, 0x1e3a5f, 0x162238);
    grid.position.y = 0.002;
    this.gridHelper = grid;
    this.scene.add(grid);

    // Island Root Group
    this.islandRoot = new THREE.Group();
    this.scene.add(this.islandRoot);

    this._buildIslandBench();
    this._buildLinearRailAndHansArm();
    this._buildTurntable();
    this._buildInfinite200Pro();
    this._buildCentrifugeGantry();
    this._buildBrooksXPeel();
    this._buildActivePlate();
    this._buildGlassEnclosure();
    this.setInstrumentModel(this.model);
  }

  _buildIslandBench() {
    // Split bench into left Fluent bay and right automation island
    this.benchLeftUnderFluent = new THREE.Group();
    const leftTop = new THREE.Mesh(new THREE.BoxGeometry(1.24, 0.08, 1.78), this.mats.darkSlate);
    leftTop.position.set(-1.24, 0.84, -0.05);
    leftTop.receiveShadow = true;
    leftTop.castShadow = true;
    this.benchLeftUnderFluent.add(leftTop);

    const leftTrim = new THREE.Mesh(new THREE.BoxGeometry(1.25, 0.025, 1.80), this.mats.aluminum);
    leftTrim.position.set(-1.24, 0.885, -0.05);
    this.benchLeftUnderFluent.add(leftTrim);

    const leftCab = new THREE.Mesh(
      new THREE.BoxGeometry(1.16, 0.78, 1.66),
      new THREE.MeshStandardMaterial({ color: 0x111a2c, roughness: 0.65, metalness: 0.25 })
    );
    leftCab.position.set(-1.24, 0.41, -0.05);
    leftCab.castShadow = true;
    leftCab.receiveShadow = true;
    this.benchLeftUnderFluent.add(leftCab);
    this.islandRoot.add(this.benchLeftUnderFluent);

    this.benchRightIsland = new THREE.Group();
    const rightTop = new THREE.Mesh(new THREE.BoxGeometry(2.54, 0.08, 1.78), this.mats.darkSlate);
    rightTop.position.set(0.65, 0.84, -0.05);
    rightTop.receiveShadow = true;
    rightTop.castShadow = true;
    this.benchRightIsland.add(rightTop);

    const rightTrim = new THREE.Mesh(new THREE.BoxGeometry(2.56, 0.025, 1.80), this.mats.aluminum);
    rightTrim.position.set(0.65, 0.885, -0.05);
    this.benchRightIsland.add(rightTrim);

    const rightCab = new THREE.Mesh(
      new THREE.BoxGeometry(2.42, 0.78, 1.66),
      new THREE.MeshStandardMaterial({ color: 0x111a2c, roughness: 0.65, metalness: 0.25 })
    );
    rightCab.position.set(0.65, 0.41, -0.05);
    rightCab.castShadow = true;
    rightCab.receiveShadow = true;
    this.benchRightIsland.add(rightCab);

    const strip = new THREE.Mesh(new THREE.BoxGeometry(2.44, 0.02, 0.02), this.mats.accentCyan);
    strip.position.set(0.65, 0.77, 0.76);
    this.benchRightIsland.add(strip);

    this.islandRoot.add(this.benchRightIsland);
  }

  // A single local deck frame owns the housing, rails, arms and ULF overlay.
  // The simplified head and nest geometry is for visualization only.
  _buildChassis(spec) {
    const m = this.mats;
    const group = (parent, name) => {
      const obj = new THREE.Group();
      obj.name = name;
      parent.add(obj);
      return obj;
    };
    const box = (parent, size, pos, mat, name = "") => {
      const obj = new THREE.Mesh(new THREE.BoxGeometry(...size), mat);
      obj.name = name;
      obj.position.set(...pos);
      obj.castShadow = !mat.transparent;
      obj.receiveShadow = true;
      parent.add(obj);
      return obj;
    };
    const repeat = (parent, geo, material, count, at, name) => {
      const obj = new THREE.InstancedMesh(geo, material, count);
      obj.name = name;
      const pose = new THREE.Matrix4();
      for (let i = 0; i < count; i++) obj.setMatrixAt(i, pose.makeTranslation(...at(i)));
      parent.add(obj);
    };
    const textPlate = (parent, title, width, height, pos, color) => {
      const canvas = document.createElement("canvas");
      canvas.width = 768;
      canvas.height = Math.round(768 * height / width);
      const ctx = canvas.getContext("2d");
      ctx.fillStyle = color;
      ctx.fillRect(0, 0, canvas.width, canvas.height);
      ctx.font = "bold " + Math.floor(canvas.height * .62) + "px Arial";
      ctx.fillStyle = "#ffffff";
      ctx.textAlign = "center";
      ctx.textBaseline = "middle";
      ctx.fillText(title, canvas.width / 2, canvas.height * .54, canvas.width * .93);
      const map = new THREE.CanvasTexture(canvas);
      map.colorSpace = THREE.SRGBColorSpace;
      const plate = new THREE.Mesh(new THREE.PlaneGeometry(width, height),
        new THREE.MeshBasicMaterial({ map, toneMapped: false }));
      plate.name = title;
      plate.position.set(...pos);
      parent.add(plate);
    };

    const { instrument_model: model, has_island: island } = spec;
    const [left, yMin, bottom] = spec.bbox_min_mm.map(v => v / 1000);
    const width = spec.width_mm / 1000, depth = spec.depth_mm / 1000, height = spec.height_mm / 1000;
    const mid = left + width / 2, front = -yMin, back = front - depth, center = (front + back) / 2;
    const top = bottom + height, range = spec.x_range_mm / 1000;
    const root = group(island ? this.islandRoot : this.scene, "Fluent_" + model);
    if (island) mountFluent(root);
    else root.position.set(-mid, -bottom + .035, -center);
    root.updateMatrixWorld(true);
    const body = group(root, "Chassis_" + model);
    const shell = group(body, "Housing_" + model);
    const hood = group(shell, "Canopy");
    const glass = group(body, "Door");
    const base = group(body, "Preview_nests");
    const deck = group(body, "Deck");
    const railY = .62;
    box(shell, [width, -bottom, depth - .004], [mid, bottom / 2, center - .002], m.whiteChassis);
    box(shell, [width - .02, .056, .012], [mid, bottom * .48, front - .007], m.darkSlate);
    box(shell, [width - .045, .009, .008], [mid, -.03, front - .004], m.accentCyan);
    box(shell, [width, top, .045], [mid, top / 2, back + .0225], m.whiteChassis);
    box(shell, [width - .10, .77, .018], [mid, .416, back + .054], m.darkSlate);
    for (const side of [-1, 1]) {
      const x = mid + side * (width / 2 - .026);
      box(shell, [.052, top, depth - .08], [x, top / 2, center - .04], m.whiteChassis);
      box(shell, [.042, .845, .078], [x, .423, front - .041], m.darkSlate);
      box(shell, [.008, .76, .01], [x - side * .014, .425, front - .006], m.aluminum);
    }
    box(hood, [width, .155, depth - .011], [mid, top - .0775, center - .0055], m.whiteChassis);
    box(hood, [width - .008, .123, .023], [mid, top - .085, front - .014], m.darkSlate);
    box(hood, [width - .11, .012, .015], [mid, top - .16, front - .012], m.tecanTeal);
    textPlate(hood, "Fluent " + model, .44, .102, [left + .29, top - .081, front], "#142840");
    textPlate(hood, "TECAN", .205, .074, [left + width - .18, top - .081, front], "#006f99");
    box(hood, [.075, .013, .008], [left + width - .38, top - .08, front - .004], m.ledNormal);
    box(glass, [width - .105, .818, .004], [mid, .421, front - .015], m.glass);
    box(deck, [width - .112, .01, .73], [mid, .005, -.32], m.aluminum);
    repeat(deck, new THREE.BoxGeometry(.0028, .002, .695), m.brushedSteel, spec.grid_count,
      i => [(spec.grid_origin_x_mm + i * spec.grid_pitch_mm) / 1000, .011, -.321], "Deck_grid");
    box(deck, [width - .13, .020, .032], [mid, .012, .053], m.darkSlate);
    repeat(deck, new THREE.BoxGeometry(.002, .013, .002), m.whiteChassis, spec.grid_count,
      i => [(spec.grid_origin_x_mm + i * spec.grid_pitch_mm) / 1000, .012, .070], "Grid_ticks");
    box(deck, [range, .088, .058], [range / 2, railY, -.638], m.aluminum, "X_rail");
    for (const dy of [-.026, .026]) box(deck, [range, .012, .012], [range / 2, railY + dy, -.606], m.brushedSteel);
    box(deck, [range, .012, .005], [range / 2, railY, -.606], m.accentCyan);

    const stations = island ? Object.fromEntries(Object.entries(this.deckStations)
      .map(([id, row]) => [id, row.center_m.map(v => v * 1000)])) : spec.preview_stations_mm;
    for (const [id, xyz] of Object.entries(stations)) {
      const { x, y, z } = deckPoint(xyz);
      if (id === "3-1" || id === "4-1") {
        for (const dx of [-.047, .047]) box(base, [.006, y, .112], [x + dx, y / 2, z], m.aluminum);
        for (let j = 0; j < 5; j++) box(base, [.094, .006, .134], [x, y - .004 - j * .056, z], m.brushedSteel);
        continue;
      }
      box(base, [.144, .008, .102], [x, .014, z], m.darkSlate);
      if (id === "tips" || id === "27/4") {
        box(base, [.128, .063, .085], [x, .050, z], m.whiteChassis);
        box(base, [.128, .009, .085], [x, .086, z], m.tecanTeal);
        repeat(base, new THREE.CylinderGeometry(.0035, .003, .012, 8), m.tipPlastic, 96,
          i => [x + (i % 12 - 5.5) * .009, .092, z + (Math.floor(i / 12) - 3.5) * .009], "Tips_96");
      } else if (id === "trough" || id === "33/5") {
        box(base, [.128, .029, .085], [x, .032, z], m.whiteChassis);
        repeat(base, new THREE.BoxGeometry(.008, .002, .076), m.tecanTeal, 12,
          i => [x + (i - 5.5) * .010, .047, z], "Trough");
      } else if (id.startsWith("waste")) {
        box(base, [.128, y, .085], [x, y / 2, z], m.darkSlate);
        box(base, [.114, .002, .070], [x, y, z], m.blackPlate);
      } else {
        for (const side of [-1, 1]) box(base, [.004, .006, .095], [x + side * .067, .021, z], m.tecanTeal);
      }
    }
    const plate = island ? null : this.activePlate.clone();
    if (plate) base.add(plate);
    const arms = {};
    for (const name of spec.arms) {
      const bridge = group(body, name + "_X_Bridge");
      const head = group(bridge, name + "_TCP");
      const material = name === "FCA" ? m.tecanTeal : name === "RGA" ? m.whiteChassis : m.aluminum;
      box(bridge, [.105, .092, .715], [0, railY, -.316], material);
      box(bridge, [.087, .015, .64], [0, railY - .053, -.316], m.brushedSteel);
      textPlate(bridge, name, .102, .047, [0, railY, .042], "#113752");
      const rod = box(bridge, [.026, 1, .026], [0, 0, 0], m.brushedSteel);
      const tips = [];
      if (name === "FCA") {
        box(head, [.078, .146, .117], [0, .21, .0315], material);
        for (let i = 0; i < 8; i++) {
          box(head, [.042, .056, .007], [0, .113, i * .009], m.brushedSteel);
          box(head, [.004, .043, .004], [0, .0665, i * .009], m.aluminum);
          const tip = new THREE.Mesh(new THREE.ConeGeometry(.0038, .045, 10), m.tipPlastic);
          tip.rotation.x = Math.PI;
          tip.position.set(0, .0225, i * .009);
          head.add(tip);
          tips.push(tip);
        }
      } else if (name === "RGA") {
        box(head, [.098, .105, .095], [0, .145, 0], m.darkSlate);
        box(head, [.154, .034, .081], [0, .081, 0], material);
        for (const side of [-1, 1]) {
          box(head, [.008, .067, .016], [side * .069, .0365, 0], m.brushedSteel);
          box(head, [.009, .009, .065], [side * .069, .0045, 0], m.accentCyan);
        }
      } else {
        box(head, [.151, .154, .112], [0, .119, 0], material);
        box(head, [.14, .035, .089], [0, .046, 0], m.darkSlate);
        repeat(head, new THREE.CylinderGeometry(.0026, .001, .030, 6), m.tipPlastic, 96,
          i => [(i % 12 - 5.5) * .009, .015, (Math.floor(i / 12) - 3.5) * .009], "MCA96_tips");
      }
      const park = new THREE.Vector3(range * ({ FCA: .17, MCA96: .55, RGA: .87 })[name], .234, -.34);
      const move = (target = park, channel = null, allTips = false) => {
        bridge.position.x = target.x;
        head.position.set(0, target.y, target.z - (channel == null ? 0 : channel - 1) * .009);
        const h = railY - target.y - .14;
        rod.position.set(0, railY - h / 2, head.position.z);
        rod.scale.y = h;
        tips.forEach((tip, i) => {
          tip.visible = allTips || i + 1 === channel;
          tip.material = this.oemTrack ? m.activeOemTip : m.tipPlastic;
        });
      };
      move();
      arms[name] = { move, head };
    }
    return { root, body, shell, hood, glass, base, plate, arms, stations };
  }

  setInstrumentModel(model) {
    const spec = this.family[model];
    if (!spec) throw new Error("Unknown Fluent model");
    if (this.model !== model) this.setOemTrack(null);
    this.model = model;
    this.canvas.dataset.model = model;
    if (!this.webglReady) return;
    if (!this.chassis.has(model)) this.chassis.set(model, this._buildChassis(spec));
    this.current = this.chassis.get(model);
    this.islandRoot.visible = spec.has_island;
    for (const [id, unit] of this.chassis) unit.root.visible = id === model;
    this.current.body.visible = true;
    this.current.glass.visible = this.showEnclosure && !spec.has_island;
    if (spec.has_island) {
      const wrapper = this.current.root;
      for (const id of [...DECK_LABELS, "waste_chute"]) {
        const v = deckPoint(this.current.stations[id]).applyMatrix4(wrapper.matrixWorld);
        Object.assign(STATION_COORDS[id], { x: v.x, y: v.y, z: v.z });
      }
    }
    this.dirty = true;
    this.viewChanged = true;
    this._buildLabels();
  }

  _previewStandalone() {
    const { arms, plate, stations } = this.current;
    const { step, progress, plateStation } = this.state.preview || {};
    for (const arm of Object.values(arms)) arm.move();
    plate.position.copy(deckPoint(stations[plateStation] || stations.plate_1));
    if (!step) return;
    const key = step.device.split("_")[1].toUpperCase();
    const a = deckPoint(stations[step.from_station]), b = deckPoint(stations[step.to_station]);
    const t = smoothstep(clamp((progress - .22) / .56, 0, 1));
    const p = a.clone().lerp(b, t);
    if (key === "RGA") {
      p.y += Math.sin(Math.PI * progress) * .22;
      plate.position.copy(p);
    } else {
      p.y += .014 + .18 * (1 + Math.cos(4 * Math.PI * progress)) / 2;
    }
    arms[key].move(p, null, step.action !== "drop_tips");
  }

  _buildLinearRailAndHansArm() {
    const g = new THREE.Group();
    // 7th-axis linear rail running front-center of the island (x = -0.55 to +1.35, z = 0.25)
    const railBeam = new THREE.Mesh(new THREE.BoxGeometry(2.10, 0.08, 0.16), this.mats.aluminum);
    railBeam.position.set(0.38, 0.93, 0.26);
    railBeam.castShadow = true;
    railBeam.receiveShadow = true;
    g.add(railBeam);

    for (const gz of [0.21, 0.31]) {
      const guide = new THREE.Mesh(new THREE.BoxGeometry(2.06, 0.015, 0.016), this.mats.brushedSteel);
      guide.position.set(0.38, 0.975, gz);
      g.add(guide);
    }

    // Sliding Carriage + Hans 6-Axis Articulated Collaborative Arm
    this.railCarriage = new THREE.Group();
    this.railCarriage.position.set(-0.45, 0.99, 0.26);

    const carriagePlate = new THREE.Mesh(new THREE.BoxGeometry(0.24, 0.04, 0.20), this.mats.darkSlate);
    this.railCarriage.add(carriagePlate);

    const basePed = new THREE.Mesh(new THREE.CylinderGeometry(0.075, 0.088, 0.12, 20), this.mats.whiteChassis);
    basePed.position.y = 0.08;
    basePed.castShadow = true;
    this.railCarriage.add(basePed);

    // J1 Rotating Turret
    this.armJ1 = new THREE.Group();
    this.armJ1.position.y = 0.14;
    const j1Hub = new THREE.Mesh(new THREE.CylinderGeometry(0.062, 0.068, 0.09, 18), this.mats.tecanTeal);
    this.armJ1.add(j1Hub);

    // J2 Shoulder + Upper Arm
    this.armJ2 = new THREE.Group();
    this.armJ2.position.y = 0.05;
    const upperArm = new THREE.Mesh(new THREE.CylinderGeometry(0.036, 0.042, 0.36, 14), this.mats.whiteChassis);
    upperArm.position.y = 0.18;
    upperArm.castShadow = true;
    this.armJ2.add(upperArm);

    const elbowCap = new THREE.Mesh(new THREE.SphereGeometry(0.045, 14, 14), this.mats.darkSlate);
    elbowCap.position.y = 0.36;
    this.armJ2.add(elbowCap);

    // J3 Elbow + Forearm
    this.armJ3 = new THREE.Group();
    this.armJ3.position.y = 0.36;
    const forearm = new THREE.Mesh(new THREE.CylinderGeometry(0.028, 0.034, 0.32, 14), this.mats.whiteChassis);
    forearm.position.y = 0.16;
    forearm.castShadow = true;
    this.armJ3.add(forearm);

    // Wrist + Parallel Plate Gripper
    this.armWrist = new THREE.Group();
    this.armWrist.position.y = 0.32;
    const wristBody = new THREE.Mesh(new THREE.CylinderGeometry(0.026, 0.026, 0.07, 12), this.mats.darkSlate);
    this.armWrist.add(wristBody);
    const gripBar = new THREE.Mesh(new THREE.BoxGeometry(0.11, 0.02, 0.032), this.mats.aluminum);
    gripBar.position.y = 0.045;
    this.armWrist.add(gripBar);
    for (const fx of [-0.046, 0.046]) {
      const f = new THREE.Mesh(new THREE.BoxGeometry(0.012, 0.055, 0.026), this.mats.accentCyan);
      f.position.set(fx, 0.075, 0);
      this.armWrist.add(f);
    }
    this.armGripperTip = new THREE.Object3D();
    this.armGripperTip.name = "HANS_Grip_TCP";
    this.armGripperTip.position.set(0, 0.09, 0);
    this.armWrist.add(this.armGripperTip);

    this.armJ3.add(this.armWrist);
    this.armJ2.add(this.armJ3);
    this.armJ1.add(this.armJ2);
    this.railCarriage.add(this.armJ1);
    g.add(this.railCarriage);

    this.islandRoot.add(g);
  }

  _buildTurntable() {
    const g = new THREE.Group();
    g.position.set(0.05, 0.90, -0.32);

    const base = new THREE.Mesh(new THREE.CylinderGeometry(0.105, 0.12, 0.08, 24), this.mats.darkSlate);
    base.position.y = 0.04;
    base.castShadow = true;
    g.add(base);

    this.turntableRotor = new THREE.Group();
    this.turntableRotor.position.y = 0.095;
    const disc = new THREE.Mesh(new THREE.CylinderGeometry(0.095, 0.095, 0.02, 24), this.mats.brushedSteel);
    this.turntableRotor.add(disc);
    const nest = new THREE.Mesh(new THREE.BoxGeometry(0.135, 0.012, 0.092), this.mats.tecanTeal);
    nest.position.y = 0.014;
    this.turntableRotor.add(nest);
    g.add(this.turntableRotor);

    this.islandRoot.add(g);
  }

  _buildInfinite200Pro() {
    const g = new THREE.Group();
    g.position.set(0.72, 0.90, -0.44);

    // Signature chamfered Tecan Infinite 200 PRO chassis
    const body = new THREE.Mesh(new THREE.BoxGeometry(0.42, 0.30, 0.44), this.mats.whiteChassis);
    body.position.y = 0.15;
    body.castShadow = true;
    body.receiveShadow = true;
    g.add(body);

    const visor = new THREE.Mesh(new THREE.BoxGeometry(0.40, 0.12, 0.03), this.mats.darkSlate);
    visor.position.set(0, 0.22, 0.215);
    g.add(visor);

    this.readerLed = new THREE.Mesh(new THREE.BoxGeometry(0.24, 0.016, 0.015), this.mats.ledNormal.clone());
    this.readerLed.position.set(0, 0.24, 0.232);
    g.add(this.readerLed);

    // Motorized sliding plate tray
    this.readerTray = new THREE.Group();
    this.readerTray.position.set(0, 0.10, 0.06);
    const trayBed = new THREE.Mesh(new THREE.BoxGeometry(0.155, 0.016, 0.115), this.mats.brushedSteel);
    this.readerTray.add(trayBed);
    g.add(this.readerTray);

    // Optical 600 nm scan beam indicator
    this.readerScanBeam = new THREE.Mesh(
      new THREE.CylinderGeometry(0.018, 0.035, 0.14, 16),
      new THREE.MeshBasicMaterial({ color: 0x38bdf8, transparent: true, opacity: 0.45 })
    );
    this.readerScanBeam.position.set(0, 0.16, 0.08);
    this.readerScanBeam.visible = false;
    g.add(this.readerScanBeam);

    this.islandRoot.add(g);
  }

  _buildCentrifugeGantry() {
    const g = new THREE.Group();
    g.position.set(1.42, 0.90, -0.32);

    // Hettich Centrifuge cylindrical drum
    const drum = new THREE.Mesh(new THREE.CylinderGeometry(0.22, 0.23, 0.26, 28), this.mats.whiteChassis);
    drum.position.y = 0.13;
    drum.castShadow = true;
    g.add(drum);

    const innerWell = new THREE.Mesh(new THREE.CylinderGeometry(0.17, 0.17, 0.02, 24), this.mats.darkSlate);
    innerWell.position.y = 0.255;
    g.add(innerWell);

    this.centrifugeRotor = new THREE.Mesh(new THREE.BoxGeometry(0.24, 0.018, 0.09), this.mats.brushedSteel);
    this.centrifugeRotor.position.y = 0.265;
    g.add(this.centrifugeRotor);

    // Hinged Hatch Lid
    this.centrifugeLidPivot = new THREE.Group();
    this.centrifugeLidPivot.position.set(0, 0.265, -0.20);
    const lid = new THREE.Mesh(new THREE.CylinderGeometry(0.21, 0.21, 0.028, 24), this.mats.darkSlate);
    lid.position.set(0, 0.014, 0.20);
    this.centrifugeLidPivot.add(lid);
    g.add(this.centrifugeLidPivot);

    // Overhead Loading Gantry Arch
    for (const px of [-0.26, 0.26]) {
      const col = new THREE.Mesh(new THREE.BoxGeometry(0.032, 0.56, 0.032), this.mats.aluminum);
      col.position.set(px, 0.28, 0);
      g.add(col);
    }
    const bridge = new THREE.Mesh(new THREE.BoxGeometry(0.56, 0.04, 0.05), this.mats.aluminum);
    bridge.position.set(0, 0.56, 0);
    g.add(bridge);

    this.centrifugeGantryHead = new THREE.Mesh(new THREE.BoxGeometry(0.09, 0.07, 0.08), this.mats.tecanTeal);
    this.centrifugeGantryHead.position.set(0, 0.50, 0);
    g.add(this.centrifugeGantryHead);

    this.islandRoot.add(g);
  }

  _buildBrooksXPeel() {
    const g = new THREE.Group();
    g.position.set(1.42, 0.90, 0.34);

    const chassis = new THREE.Mesh(new THREE.BoxGeometry(0.30, 0.24, 0.24), this.mats.darkSlate);
    chassis.position.set(0.06, 0.12, 0);
    chassis.castShadow = true;
    g.add(chassis);

    // Peel tape spool
    this.xpeelSpool = new THREE.Mesh(new THREE.CylinderGeometry(0.055, 0.055, 0.04, 18), this.mats.accentCyan);
    this.xpeelSpool.rotation.x = Math.PI / 2;
    this.xpeelSpool.position.set(0.06, 0.21, 0.125);
    g.add(this.xpeelSpool);

    // Sliding plate nest
    this.xpeelStage = new THREE.Mesh(new THREE.BoxGeometry(0.145, 0.018, 0.10), this.mats.brushedSteel);
    this.xpeelStage.position.set(-0.08, 0.08, 0);
    g.add(this.xpeelStage);

    this.islandRoot.add(g);
  }

  _buildActivePlate() {
    // 96-well transparent-bottom black microplate with dynamic well canvas texture
    this.plateCanvas = document.createElement("canvas");
    this.plateCanvas.width = 256;
    this.plateCanvas.height = 170;
    this.plateTex = new THREE.CanvasTexture(this.plateCanvas);
    this.updatePlateTexture(null, "empty");

    const topMat = new THREE.MeshStandardMaterial({ map: this.plateTex, roughness: 0.35, metalness: 0.1 });
    const mats = [
      this.mats.blackPlate,
      this.mats.blackPlate,
      topMat,
      this.mats.blackPlate,
      this.mats.blackPlate,
      this.mats.blackPlate,
    ];
    this.activePlate = new THREE.Mesh(new THREE.BoxGeometry(0.128, 0.015, 0.085), mats);
    this.activePlate.castShadow = true;
    this.activePlate.position.set(-0.78, 1.12, -0.10);
    this.islandRoot.add(this.activePlate);
  }

  updatePlateTexture(wellsMap, mode = "empty") {
    if (!this.plateCanvas) return;
    const ctx = this.plateCanvas.getContext("2d");
    const W = this.plateCanvas.width;
    const H = this.plateCanvas.height;
    ctx.fillStyle = "#0f172a";
    ctx.fillRect(0, 0, W, H);
    ctx.strokeStyle = "#334155";
    ctx.lineWidth = 4;
    ctx.strokeRect(4, 4, W - 8, H - 8);

    const rows = "ABCDEFGH";
    const padX = 18;
    const padY = 16;
    const stepX = (W - padX * 2) / 11;
    const stepY = (H - padY * 2) / 7;

    for (let r = 0; r < 8; r++) {
      for (let c = 0; c < 12; c++) {
        const pos = `${rows[r]}${c + 1}`;
        let color = "#1e293b";
        if (wellsMap && wellsMap[pos]) {
          const w = wellsMap[pos];
          if (w.status === "OVER") {
            color = "#ef4444";
          } else if (typeof w.value === "number") {
            const norm = clamp((w.value - 0.04) / 1.5, 0, 1);
            const blue = Math.round(lerp(90, 255, norm));
            const green = Math.round(lerp(130, 80, norm));
            color = `rgb(30, ${green}, ${blue})`;
          }
        } else if (mode === "blue_ink" && c >= 2 && c <= 5) {
          const intensity = clamp(1 - (r / 8) * 0.65, 0.2, 1);
          color = `rgba(37, 99, 235, ${intensity})`;
        } else if (mode === "water" && c === 0) {
          color = "#38bdf8";
        }
        ctx.beginPath();
        ctx.arc(padX + c * stepX, padY + r * stepY, 6.2, 0, Math.PI * 2);
        ctx.fillStyle = color;
        ctx.fill();
      }
    }
    if (this.plateTex) this.plateTex.needsUpdate = true;
  }

  _buildGlassEnclosure() {
    // R72-inspired glass safety hood frame (toggleable)
    this.enclosureGroup = new THREE.Group();
    const frameMat = new THREE.MeshStandardMaterial({ color: 0x1e293b, roughness: 0.4, metalness: 0.6 });
    const h = 1.16;
    const yBase = 0.90;
    const corners = [
      [-1.80, -0.93],
      [1.88, -0.93],
      [-1.80, 0.83],
      [1.88, 0.83],
    ];
    for (const [cx, cz] of corners) {
      const post = new THREE.Mesh(new THREE.BoxGeometry(0.035, h, 0.035), frameMat);
      post.position.set(cx, yBase + h / 2, cz);
      this.enclosureGroup.add(post);
    }
    // Single black front cross-beam above Tecan (R72 detail)
    const frontBeam = new THREE.Mesh(new THREE.BoxGeometry(3.72, 0.04, 0.04), frameMat);
    frontBeam.position.set(0.04, yBase + h, 0.83);
    this.enclosureGroup.add(frontBeam);

    const backBeam = new THREE.Mesh(new THREE.BoxGeometry(3.72, 0.04, 0.04), frameMat);
    backBeam.position.set(0.04, yBase + h, -0.93);
    this.enclosureGroup.add(backBeam);

    const frontGlass = new THREE.Mesh(new THREE.PlaneGeometry(3.64, h - 0.08), this.mats.glass);
    frontGlass.position.set(0.04, yBase + h / 2, 0.83);
    this.enclosureGroup.add(frontGlass);

    this.islandRoot.add(this.enclosureGroup);
  }

  tipLengthMm() {
    return 95;
  }

  setOemTrack(track) {
    if (track && track.instrument_model !== this.model) this.setInstrumentModel(track.instrument_model);
    if (this.oemTrack === track) return;
    this.dirty = true;
    if (this.oemTrack) {
      this.state = this.beforeOemState;
      if (this.oemOverlay) {
        this.oemOverlay.removeFromParent();
        this.oemOverlay.traverse(obj => {
          if (obj.isInstancedMesh) obj.dispose();
          obj.geometry?.dispose();
          obj.material?.dispose();
        });
        this.oemOverlay = null;
        this.activePlate.visible = true;
        this.current.base.visible = true;
      }
    }
    this.oemTrack = track;
    if (!track) return;
    this.beforeOemState = { ...this.state };
    if (!this.webglReady) return;
    this.activePlate.visible = false;
    const group = this.oemOverlay = new THREE.Group();
    this.current.root.add(group);
    this.current.base.visible = this.model === "780";
    group.updateMatrixWorld(true);
    const segments = [];
    const previous = {};
    for (const row of track.waypoints) {
      const points = row.planned_waypoints.map(p => deckPoint(p.mapped_xyz_mm));
      if (points.length === 1 && previous[row.arm]) points.unshift(previous[row.arm]);
      for (let i = 1; i < points.length; i++) segments.push(points[i - 1], points[i]);
      if (points.length) previous[row.arm] = points.at(-1);
    }
    const overlay = { transparent: true, depthWrite: false, depthTest: false, toneMapped: false };
    const line = new THREE.LineSegments(new THREE.BufferGeometry().setFromPoints(segments),
      new THREE.LineDashedMaterial({ ...overlay, color: 0x53edff, opacity: .68,
        dashSize: .009, gapSize: .005 }));
    line.computeLineDistances();
    line.name = "ULF_Plan";
    line.renderOrder = 60;
    group.add(line);
    const marker = (geometry, color, opacity, order) => {
      const mesh = new THREE.Mesh(geometry, new THREE.MeshBasicMaterial({ ...overlay, color, opacity, side: THREE.DoubleSide }));
      mesh.renderOrder = order;
      group.add(mesh);
      return mesh;
    };
    // Mark each recorded delivery point at its reported depth, not the approach height.
    for (const row of track.waypoints.filter(w => w.action === "Dispense" && w.well && w.completed_positions.length)) {
      const well = marker(new THREE.SphereGeometry(.0018, 12, 8), 0x067197, 1, 62);
      well.name = "Dispense_" + row.well;
      const point = row.completed_positions.find(p => p.t_sec === row.liquid_position_sec) || row.completed_positions.at(-1);
      well.position.copy(deckPoint(point.mapped_xyz_mm));
    }
    // Standalone consumables are schematic. Only Copy 3 has independent
    // deck references. Never move a trajectory point to fit this geometry.
    if (this.model !== "780" || track.alignment) {
      const seen = new Set();
      for (const row of track.waypoints) {
        if (this.model === "780" && row.action !== "Dispense") continue;
        if (!["TipPick", "Aspirate", "Dispense", "TipDrop"].includes(row.action) || seen.has(row.action)) continue;
        seen.add(row.action);
        const plate = row.action === "Dispense", grid = plate || row.action === "TipPick";
        const point = row.completed_positions.at(-1)?.mapped_xyz_mm || row.mapped_xyz_mm;
        const pos = deckPoint(point);
        if (row.reference_xy_mm) [pos.x, pos.z] = [row.reference_xy_mm[0] / 1000, -row.reference_xy_mm[1] / 1000];
        if (grid) {
          const well = row.well || "A1";
          pos.x += (6.5 - Number(well.slice(1))) * .009;
          pos.z += (3.5 - "ABCDEFGH".indexOf(well[0])) * .009;
        }
        const h = Math.max(.01, pos.y - .012);
        const footprint = new THREE.Mesh(new THREE.BoxGeometry(.128, h, .085),
          new THREE.MeshStandardMaterial({ color: plate || row.action === "TipDrop" ? 0x243149 : 0x208da7 }));
        footprint.position.set(pos.x, .012 + h / 2, pos.z);
        footprint.name = "Illustration_" + row.action;
        group.add(footprint);
        if (grid) {
          const rims = new THREE.InstancedMesh(new THREE.RingGeometry(.003, .0038, 20),
            new THREE.MeshStandardMaterial({ color: 0xade4f2, side: THREE.DoubleSide }), 96);
          for (let i = 0; i < 96; i++) {
            rims.setMatrixAt(i, new THREE.Matrix4().makeRotationX(-Math.PI / 2)
              .setPosition((i % 12 - 5.5) * .009, h / 2 + .0001, (Math.floor(i / 12) - 3.5) * .009));
          }
          footprint.add(rims);
        }
      }
    }
    this.oemRing = marker(new THREE.RingGeometry(.004, .0051, 64), 0xffbe50, 1, 63);
    this.oemRing.rotation.x = -Math.PI / 2;
    this.oemHalo = marker(new THREE.RingGeometry(.003, .008, 64), 0xffbb47, .19, 61);
    this.oemHalo.rotation.x = -Math.PI / 2;
    // The trace identifies MCA384. Do not drive a different CAD head (MCA96).
    this.oemMca = marker(new THREE.OctahedronGeometry(.011), 0x87c7ff, .95, 62);
    this.oemMca.name = "MCA384_ToolPoint";
    this.oemMca.visible = false;
    this.oemDot = marker(new THREE.SphereGeometry(.0015, 16, 12), 0xffffff, 1, 65);
    this.oemDot.name = "FCA_ToolPoint";
    this.oemDotGlow = marker(new THREE.SphereGeometry(.0025, 16, 12), 0x00b6fc, .53, 64);
    this.oemRga = marker(new THREE.SphereGeometry(.002, 16, 12), 0xfff3cb, 1, 64);
    this.oemRga.name = "RGA_ToolPoint";
  }

  _driveOemFrame(frame) {
    const { positions, target } = frame;
    this.oemMca.visible = Boolean(positions.MCA384);
    if (positions.MCA384) this.oemMca.position.copy(deckPoint(positions.MCA384.xyz));
    this.oemRing.visible = this.oemHalo.visible = frame.index >= 0;
    const goal = target.reference_xy_mm;
    const liquid = target.completed_positions?.find(p => p.t_sec === target.liquid_position_sec);
    const end = liquid?.mapped_xyz_mm || target.completed_positions?.at(-1)?.mapped_xyz_mm || target.mapped_xyz_mm;
    this.oemRing.position.copy(deckPoint(goal ? [...goal, end[2]] : end));
    const markerScale = this.activePreset === "oem_wells" ? 1 : 3;
    for (const obj of [this.oemRing, this.oemHalo, this.oemDot, this.oemDotGlow]) obj.scale.setScalar(markerScale);
    this.oemHalo.position.copy(this.oemRing.position);
    // Focus can change on adjacent milliseconds. Each marker stays on its own arm.
    this.oemDot.visible = this.oemDotGlow.visible = Boolean(positions.FCA);
    if (positions.FCA) {
      this.oemDot.position.copy(deckPoint(positions.FCA.xyz));
      this.oemDotGlow.position.copy(this.oemDot.position);
    }
    this.oemRga.visible = Boolean(positions.RGA);
    this.oemRga.scale.setScalar(markerScale);
    if (positions.RGA) this.oemRga.position.copy(deckPoint(positions.RGA.xyz));
    this._driveDeckArms(positions);
  }

  _driveDeckArms(positions) {
    for (const [name, arm] of Object.entries(this.current.arms)) {
      const pose = positions[name];
      const channel = name === "FCA" && pose && pose.loaded !== false ? pose.channel || 1 : null;
      arm.move(pose ? deckPoint(pose.xyz) : undefined, channel, pose?.all && pose.loaded);
    }
  }

  _buildLabels() {
    this.labelEls = {};
    this.labelsLayer.innerHTML = "";
    this.labelStations = STATION_COORDS;
    if (this.model !== "780") {
      this.labelStations = {};
      for (const [id, xyz] of Object.entries(this.current.stations)) {
        const pos = this.current.root.localToWorld(deckPoint(xyz));
        const label = { tips: "吸头架", trough: "试剂槽", waste: "废头位" }[id] || "板位 " + id.at(-1);
        this.labelStations[id] = { ...pos, label };
      }
    }
    for (const [id, info] of Object.entries(this.labelStations)) {
      const el = document.createElement("div");
      el.className = "station-pin";
      el.textContent = DECK_LABELS.includes(id) ? id : info.label;
      el.title = info.label;
      this.labelsLayer.appendChild(el);
      this.labelEls[id] = el;
    }
  }

  setShowLabels(show) {
    this.dirty = true;
    this.showLabels = Boolean(show);
    if (this.labelsLayer) this.labelsLayer.style.display = this.showLabels ? "block" : "none";
  }

  setShowEnclosure(show) {
    this.dirty = true;
    this.showEnclosure = Boolean(show);
    if (this.enclosureGroup) this.enclosureGroup.visible = this.showEnclosure;
    if (this.current) this.current.glass.visible = this.model !== "780" && this.showEnclosure;
  }

  setTheme(theme) {
    this.dirty = true;
    this.theme = theme;
    if (!this.webglReady) return;
    if (theme === "light") {
      this.floorMesh.material.color.setHex(0xdbe4ef);
    } else {
      this.floorMesh.material.color.setHex(0x0b1222);
    }
  }

  setCameraPreset(presetId, instant = false) {
    if (presetId === "fluent") presetId = "fluent_deck";
    if (presetId === "oem_wells" && !this.oemTrack && this.model !== "780") presetId = "fluent_deck";
    let p = CAMERA_PRESETS[presetId] || CAMERA_PRESETS.overview;
    const aspect = this.camera?.aspect || 1.4;
    const firstWell = this.oemTrack?.waypoints.find(w => w.action === "Dispense");
    if (presetId === "oem_wells" && firstWell && this.current && !this.oemTrack.alignment) {
      const center = this.current.root.localToWorld(deckPoint(firstWell.mapped_xyz_mm));
      center.add(new THREE.Vector3(.015, .045, .012));
      p = { id: presetId, pos: center.clone().add(new THREE.Vector3(.145, .26, .315)).toArray(), target: center.toArray() };
    } else if (this.model !== "780") {
      const spec = this.family[this.model];
      const width = spec.width_mm / 1000;
      // Fit the entire housing or the working surface, without scaling meshes.
      const distance = Math.max(this.oemTrack ? 2.92 : 2.6, .6 + (width + .32) * 1.58 / aspect);
      // Reserve space for the coordinate card above the housing on narrow screens.
      const centerY = this.oemTrack ? .805 + Math.max(0, 1.52 - aspect) * .25 : .61;
      const close = Math.max(1.22, .30 + width * 1.39 / aspect);
      if (presetId === "top_topology")
        p = { id: presetId, pos: [0, Math.max(1.93, close + .4), .02], target: [0, .14, 0] };
      else if (presetId === "fluent_deck")
        p = { id: presetId, pos: [.08, .35 + close * .48, close * .88], target: [0, .35, 0] };
      else p = { id: "overview", pos: [distance * .19, centerY + distance * .18, distance], target: [0, centerY, 0] };
    } else if (presetId === "fluent_deck" && this.oemTrack) {
      // Keep the MCA384 approach in the exposed deck area beside the HUD.
      p = { id: presetId, pos: [-2.85, 1.66, -.278], target: [-1.38, 1.10, -.489] };
    } else if (presetId === "oem_wells" && !this.oemTrack) {
      p = { id: presetId, pos: [-1.785, 1.295, .276], target: [-1.46, .997, .095] };
    } else if (presetId === "overview") {
      p = { ...p, pos: [-.08, 2.82, Math.max(4.72, 6.5 / aspect)] };
    }
    if (this.current) this.current.hood.visible = p.id === "overview" || this.model === "780";
    this.dirty = true;
    this.activePreset = p.id;
    this.userOrbited = false;
    if (!this.webglReady) return;
    this.controls.minDistance = p.id === "oem_wells" ? .15 : .55;
    if (instant || this.cameraLocked || window.matchMedia("(prefers-reduced-motion: reduce)").matches) {
      // Flush pending orbit damping before locking to a reproducible pose.
      this.controls.enableDamping = false;
      this.controls.update();
      this.controls.enableDamping = true;
      this.camera.position.set(...p.pos);
      this.controls.target.set(...p.target);
      this.controls.update();
      this._camLerp = null;
    } else {
      this._camLerp = {
        fromPos: this.camera.position.clone(),
        toPos: new THREE.Vector3(...p.pos),
        fromTgt: this.controls.target.clone(),
        toTgt: new THREE.Vector3(...p.target),
        startTime: performance.now(),
      };
    }
  }

  setCameraLock(locked) {
    this.cameraLocked = Boolean(locked);
    if (this.webglReady && this.controls) {
      this.controls.enabled = !this.cameraLocked;
      if (this.cameraLocked) {
        this.setCameraPreset(this.activePreset, true);
      }
    }
  }

  applyState(nextState) {
    this.dirty = true;
    Object.assign(this.state, nextState);
  }

  _updateKinematics(dt) {
    const s = this.state;

    if (this.oemTrack && s.oemFrame) this._driveOemFrame(s.oemFrame);
    else if (this.model === "780" && !this.oemTrack) this._driveDeckArms(s.deckPose);

    // Smooth camera preset transition
    if (this._camLerp && !this.cameraLocked) {
      const progress = (performance.now() - this._camLerp.startTime) / 480;
      const k = smoothstep(progress);
      this.camera.position.lerpVectors(this._camLerp.fromPos, this._camLerp.toPos, k);
      this.controls.target.lerpVectors(this._camLerp.fromTgt, this._camLerp.toTgt, k);
      if (progress >= 1) {
        this._camLerp = null;
        this.dirty = true; // Re-render the stationary view at full resolution.
      }
    }

    if (this.oemTrack || this.model !== "780") {
      if (!this.oemTrack) this._previewStandalone();
      this._updateLabels();
      return;
    }
    // Two-link reach to the world target, with the gripper pointing down.
    // The rail and links are evaluated directly, so seeking is frame-rate independent.
    this.railCarriage.position.x = clamp(s.railX, -.58, 1.32);
    const dx = s.armTarget.x - this.railCarriage.position.x;
    const dz = s.armTarget.z - this.railCarriage.position.z;
    const dy = s.armTarget.y + this.armGripperTip.position.y -
      (this.railCarriage.position.y + this.armJ1.position.y + this.armJ2.position.y);
    const reach = Math.hypot(dx, dz);
    const a = this.armJ3.position.y, b = this.armWrist.position.y;
    const elbow = Math.acos(clamp((reach ** 2 + dy ** 2 - a ** 2 - b ** 2) / (2 * a * b), -1, 1));
    this.armJ1.rotation.y = Math.atan2(dx, dz);
    this.armJ2.rotation.x = s.armSafePark ? -.15 : Math.atan2(reach, dy) -
      Math.atan2(b * Math.sin(elbow), a + b * Math.cos(elbow));
    this.armJ3.rotation.x = s.armSafePark ? 1.35 : elbow;
    this.armWrist.rotation.x = Math.PI - this.armJ2.rotation.x - this.armJ3.rotation.x;
    // The jaws straddle the short sides even as the base turns along the rail.
    this.armWrist.rotation.y = this.armJ1.rotation.y - s.plateRotY - Math.PI / 2;

    // 3) Turntable
    const targetRad = (s.turntableAngle * Math.PI) / 180;
    this.turntableRotor.rotation.y = targetRad;

    // 4) Infinite 200 PRO tray & LED (scan beam driven deterministically from timelineTimeSec)
    this.readerTray.position.z = readerTraySeat(s.readerTrayOpen).z - this.readerTray.parent.position.z;
    this.readerScanBeam.visible = Boolean(s.readerScanning);
    if (s.readerScanning) {
      this.readerScanBeam.position.x = Math.sin((Number(s.timelineTimeSec) || 0) * 5.0) * 0.05;
    }
    this.readerLed.material.color.setHex(s.readerFault ? 0xef4444 : (s.readerScanning ? 0x38bdf8 : 0x10b981));
    this.readerLed.material.emissive.setHex(s.readerFault ? 0xef4444 : (s.readerScanning ? 0x0284c7 : 0x10b981));

    // 5) Hettich Centrifuge & Gantry (deterministic rotation tied to timelineTimeSec; freezes when paused)
    this.centrifugeLidPivot.rotation.x = -s.centrifugeLidOpen * 1.25;
    if (s.centrifugeSpin) this.centrifugeRotor.rotation.y = (Number(s.timelineTimeSec) || 0) * 12.0;
    this.centrifugeGantryHead.position.y = 0.50 - s.centrifugeGantryZ * 0.16;

    // 6) Brooks XPeel (deterministic spool tied to timelineTimeSec; freezes when paused)
    if (s.xpeelActive) this.xpeelSpool.rotation.z = (Number(s.timelineTimeSec) || 0) * 4.5;
    this.xpeelStage.position.x = s.xpeelActive ? 0.02 : -0.08;

    // Use the bottom datum for the single visible plate.
    this.activePlate.visible = true;
    if (s.deckPlate) {
      const local = deckPoint(s.deckPlate.xyz);
      this.activePlate.position.copy(this.current.root.localToWorld(local));
      this.activePlate.position.y += .0075;
      this.activePlate.rotation.y = this.current.root.rotation.y + s.deckPlate.yaw;
    } else if (s.armHoldPlate) {
      this.armGripperTip.getWorldPosition(this.activePlate.position);
      this.activePlate.rotation.y = s.plateRotY;
    } else {
      this.activePlate.position.copy(s.platePos);
      this.activePlate.rotation.y = s.plateRotY;
    }

    this._updateLabels();
  }

  _updateLabels() {
    const s = this.state;
    // Update 2D projected station labels (anti-overlap offset applies ONLY in 2D screen pixels)
    if (this.showLabels && this.labelEls) {
      const w = this.canvas.clientWidth;
      const h = this.canvas.clientHeight;
      const v = new THREE.Vector3();
      this.camera.updateMatrixWorld();
      const armView = this.activePreset === "arm_reader";
      const visible = this.model === "780" ? labelsForPreset(this.activePreset)
        : this.oemTrack ? [] : Object.keys(this.labelStations);
      const placed = [];
      for (const [id, info] of Object.entries(this.labelStations)) {
        const el = this.labelEls[id];
        if (!el) continue;
        const onDeck = this.model === "780" && ["fluent_deck", "oem_wells"].includes(this.activePreset);
        if (DECK_LABELS.includes(id)) {
          const station = { "27/4": "吸头架", "33/4": "孔板", "33/5": "储液槽" }[id];
          const label = onDeck && (!this.oemTrack || this.oemTrack.alignment) && station ? id + " " + station : this.oemTrack && onDeck ? "模型 " + id : id;
          if (el.textContent !== label) el.textContent = label;
        }
        const center = onDeck && this.deckStations?.[id]?.center_m;
        if (center && DECK_LABELS.includes(id)) {
          v.set(center[0], center[2], -center[1]).applyMatrix4(this.current.root.matrixWorld);
        } else if (armView && id === "hans") {
          this.railCarriage.getWorldPosition(v);
        } else {
          // Keep the labels above the transfer corridor in the side view.
          v.set(info.x, armView ? 1.48 : info.y + .10, info.z);
        }
        v.project(this.camera);
        if (!visible.includes(id) || Math.abs(v.z) > 1 || Math.abs(v.x) > 1 || Math.abs(v.y) > 1) {
          el.style.display = "none";
        } else {
          // In this close-up the plate and trough are almost collinear. Keep
          // the plate label clear of the target ring over the trough behind it.
          const pxOff = onDeck ? { dx: id === "33/4" ? -42 : 0, dy: 36 }
            : armView && id === "hans" ? { dx: -94, dy: 8 }
            : LABEL_SCREEN_OFFSET_PX[id] || { dx: 0, dy: 0 };
          el.style.display = "block";
          const half = el.offsetWidth / 2 + 3;
          const x = clamp((v.x * 0.5 + 0.5) * w + pxOff.dx, half, w - half);
          let y = (0.5 - v.y * 0.5) * h + pxOff.dy;
          const gap = el.offsetHeight + 4;
          while (placed.some(p => Math.abs(x - p.x) < half + p.half && Math.abs(y - p.y) < gap)) y -= gap;
          if (y < gap || y > h - 55 ||
              (this.oemTrack && x - half < 370 && y < 345) ||
              (this.oemTrack && x + half > w - 260 && y < 68)) {
            el.style.display = "none";
            continue;
          }
          placed.push({ x, y, half });
          el.style.left = x + "px";
          el.style.top = y + "px";
          el.classList.toggle("active", s.activeStation === id);
        }
      }
    }
  }

  _startLoop() {
    let last = performance.now();
    const tick = (now) => {
      this._animFrame = requestAnimationFrame(tick);
      const dt = Math.min(0.05, (now - last) / 1000);
      last = now;
      this.beforeRender?.(now);
      if (!this.dirty && !this.resizePending && !this._camLerp) return;
      this.dirty = false;
      if (this.software) {
        const moving = this.state.isPlaying || this._camLerp;
        const playbackRatio = this.oemTrack ? Math.min(.65, 490 / this.canvas.clientWidth) : .65;
        const ratio = moving ? playbackRatio : 1;
        if (this.renderer.getPixelRatio() !== ratio) this.renderer.setPixelRatio(ratio);
      }
      if (this.resizePending) {
        this._resize();
        if (!this.userOrbited) this.setCameraPreset(this.activePreset, true);
        this.resizePending = false;
      }
      this._updateKinematics(dt);
      this.controls.update();
      this.renderer.render(this.scene, this.camera);
      this.viewChanged = false;
    };
    this._animFrame = requestAnimationFrame(tick);
  }

  _init2DFallback() {
    const ctx = this.canvas.getContext("2d");
    const draw = (now) => {
      this.beforeRender?.(now);
      const parent = this.canvas.parentElement;
      const w = (this.canvas.width = Math.max(320, parent ? parent.clientWidth : 640));
      const h = (this.canvas.height = Math.max(240, parent ? parent.clientHeight : 360));
      ctx.fillStyle = "#0b1222";
      ctx.fillRect(0, 0, w, h);
      ctx.fillStyle = "#94a3b8";
      ctx.font = "13px sans-serif";
      if (this.oemTrack && this.state.oemFrame) {
        const map = ([x,y]) => [w * (.08 + .84 * x / this.family[this.model].x_range_mm), h * (.85 - .47 * y / 700)];
        ctx.fillText("WebGL 不可用 · 仅显示 XY 投影", 18, h - 65);
        ctx.strokeStyle = "#48e6fa";
        ctx.beginPath();
        ctx.setLineDash([5, 4]);
        for (const row of this.oemTrack.waypoints) {
          row.planned_waypoints.forEach((p, i) => {
            const xy = map(p.mapped_xyz_mm);
            if (i) ctx.lineTo(...xy);
            else ctx.moveTo(...xy);
          });
        }
        ctx.stroke();
        ctx.setLineDash([]);
        ctx.fillStyle = "#ffbe50";
        ctx.beginPath();
        for (const pose of Object.values(this.state.oemFrame.positions)) {
          ctx.moveTo(...map(pose.xyz));
          ctx.arc(...map(pose.xyz), 6, 0, Math.PI * 2);
        }
        ctx.fill();
        this._animFrame = requestAnimationFrame(draw);
        return;
      }
      ctx.fillText("Fluent " + this.model + " · WebGL 不可用 · 二维示意", 18, 70);
      if (this.model !== "780") {
        const spec = this.family[this.model];
        ctx.strokeStyle = "#38bdf8";
        ctx.strokeRect(.06 * w, .26 * h, .88 * w, .53 * h);
        for (const [id, [x, y]] of Object.entries(spec.preview_stations_mm)) {
          if (this.showLabels) ctx.fillText(id, w * (.08 + .8 * x / spec.x_range_mm), h * (.8 - .53 * y / 700));
        }
        this._animFrame = requestAnimationFrame(draw);
        return;
      }
      for (const [id, st] of Object.entries(STATION_COORDS)) {
        if (!this.showLabels || !labelsForPreset(this.activePreset).includes(id)) continue;
        const sx = ((st.x + 1.9) / 3.8) * (w - 80) + 40;
        const sy = ((st.z + 0.7) / 1.4) * (h - 100) + 60;
        ctx.fillStyle = this.state.activeStation === id ? "#0ea5e9" : "#1e293b";
        ctx.strokeStyle = "#38bdf8";
        ctx.fillRect(sx - 44, sy - 18, 88, 36);
        ctx.strokeRect(sx - 44, sy - 18, 88, 36);
        ctx.fillStyle = "#f8fafc";
        ctx.font = "11px sans-serif";
        ctx.fillText(id, sx - 24, sy + 4);
      }
      this._animFrame = requestAnimationFrame(draw);
    };
    this._animFrame = requestAnimationFrame(draw);
  }
}
