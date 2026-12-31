/**
 * MetaBioFab D28 Unified 780 Mass Spec Island — Procedural Articulated Three.js Engine
 * Procedural geometry and archived simulation paths only.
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
  arm_reader: {
    id: "arm_reader",
    label_zh: "机械臂+转向台+酶标仪",
    label_en: "Arm + Turntable + Reader",
    pos: [0.18, 1.82, 2.32],
    target: [0.16, 1.02, -0.22],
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
  "27/4": { x: -1.52, y: 0.98, z: -0.25, label: "27/4 Tip Rack" },
  "33/4": { x: -1.24, y: 0.96, z: -0.18, label: "33/4 Assay Plate" },
  "33/5": { x: -1.24, y: 0.98, z: -0.34, label: "33/5 12-Trough" },
  "3-1": { x: -0.78, y: 1.12, z: -0.10, label: "3-1 Handover (Pos 11)" },
  "4-1": { x: -0.78, y: 1.12, z: -0.28, label: "4-1 Return (Pos 16)" },
  turntable: { x: 0.05, y: 1.01, z: -0.32, label: "Turntable 90°" },
  reader: { x: 0.72, y: 1.02, z: -0.36, label: "Infinite 200 PRO" },
  centrifuge: { x: 1.42, y: 1.06, z: -0.32, label: "Hettich" },
  xpeel: { x: 1.42, y: 1.01, z: 0.34, label: "Brooks XPeel" },
};

const DECK_LABELS = ["27/4", "33/4", "33/5", "3-1", "4-1"];
const ISLAND_LABELS = ["fluent", "hans", "turntable", "reader", "centrifuge", "xpeel"];
export function labelsForPreset(id) {
  if (id === "fluent_deck" || id === "fluent") return DECK_LABELS;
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

// The CAD frame is Z-up in millimetres. glTF is Y-up in metres. The 0.78
// island display scale applies equally to the rig, path and markers, never to Δ.
function deckPoint([x, y, z]) {
  return new THREE.Vector3(x / 1000, z / 1000, -y / 1000);
}

function mountFluent(group) {
  group.scale.setScalar(.78);
  group.rotation.set(0, -Math.PI / 2, 0);
  group.position.set(-1.60, .90, -.62);
  group.updateMatrixWorld(true);
}

export class D28IslandEngine {
  constructor(canvas, labelsLayer, options = {}) {
    this.canvas = canvas;
    this.labelsLayer = labelsLayer;
    this.options = options;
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
      railX: -0.45,
      armTarget: { x: -0.45, y: 1.24, z: 0.12 },
      armHoldPlate: false,
      armSafePark: false,
      fcaPos: { x: -1.52, y: 1.32, z: -0.25 },
      fcaTipsLoaded: false,
      fcaLiquidColor: null,
      mcaPos: { x: -1.35, y: 1.36, z: -0.22 },
      rgaPos: { x: -1.05, y: 1.32, z: -0.18 },
      rgaHoldPlate: false,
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
      this._buildLabels();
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
      this.controls.maxDistance = 8.5;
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
    this._buildFluent780();
    this._buildLinearRailAndHansArm();
    this._buildTurntable();
    this._buildInfinite200Pro();
    this._buildCentrifugeGantry();
    this._buildBrooksXPeel();
    this._buildActivePlate();
    this._buildGlassEnclosure();
  }

  _buildIslandBench() {
    this.benchLeftUnderFluent = new THREE.Group();
    const leftTop = new THREE.Mesh(new THREE.BoxGeometry(1.24, 0.08, 1.32), this.mats.darkSlate);
    leftTop.position.set(-1.24, 0.84, -0.05);
    leftTop.receiveShadow = true;
    leftTop.castShadow = true;
    this.benchLeftUnderFluent.add(leftTop);

    const leftTrim = new THREE.Mesh(new THREE.BoxGeometry(1.25, 0.025, 1.34), this.mats.aluminum);
    leftTrim.position.set(-1.24, 0.885, -0.05);
    this.benchLeftUnderFluent.add(leftTrim);

    const leftCab = new THREE.Mesh(
      new THREE.BoxGeometry(1.16, 0.78, 1.15),
      new THREE.MeshStandardMaterial({ color: 0x111a2c, roughness: 0.65, metalness: 0.25 })
    );
    leftCab.position.set(-1.24, 0.41, -0.05);
    leftCab.castShadow = true;
    leftCab.receiveShadow = true;
    this.benchLeftUnderFluent.add(leftCab);
    this.islandRoot.add(this.benchLeftUnderFluent);

    this.benchRightIsland = new THREE.Group();
    const rightTop = new THREE.Mesh(new THREE.BoxGeometry(2.54, 0.08, 1.32), this.mats.darkSlate);
    rightTop.position.set(0.65, 0.84, -0.05);
    rightTop.receiveShadow = true;
    rightTop.castShadow = true;
    this.benchRightIsland.add(rightTop);

    const rightTrim = new THREE.Mesh(new THREE.BoxGeometry(2.56, 0.025, 1.34), this.mats.aluminum);
    rightTrim.position.set(0.65, 0.885, -0.05);
    this.benchRightIsland.add(rightTrim);

    const rightCab = new THREE.Mesh(
      new THREE.BoxGeometry(2.42, 0.78, 1.15),
      new THREE.MeshStandardMaterial({ color: 0x111a2c, roughness: 0.65, metalness: 0.25 })
    );
    rightCab.position.set(0.65, 0.41, -0.05);
    rightCab.castShadow = true;
    rightCab.receiveShadow = true;
    this.benchRightIsland.add(rightCab);

    const strip = new THREE.Mesh(new THREE.BoxGeometry(2.44, 0.02, 0.02), this.mats.accentCyan);
    strip.position.set(0.65, 0.77, 0.53);
    this.benchRightIsland.add(strip);

    this.islandRoot.add(this.benchRightIsland);
  }

  _buildFluent780() {
    const g = new THREE.Group();
    this.proceduralFluentGroup = g;
    // Fluent 780 base deck centered around x = -1.24, z = -0.20, width 1.12m (780 chassis)
    const deck = new THREE.Mesh(new THREE.BoxGeometry(1.12, 0.04, 0.72), this.mats.aluminum);
    deck.position.set(-1.24, 0.92, -0.22);
    deck.receiveShadow = true;
    g.add(deck);

    // Back spine wall & side pillars
    const backWall = new THREE.Mesh(new THREE.BoxGeometry(1.14, 0.76, 0.07), this.mats.whiteChassis);
    backWall.position.set(-1.24, 1.30, -0.56);
    backWall.castShadow = true;
    g.add(backWall);

    const leftWall = new THREE.Mesh(new THREE.BoxGeometry(0.05, 0.76, 0.74), this.mats.whiteChassis);
    leftWall.position.set(-1.79, 1.30, -0.22);
    leftWall.castShadow = true;
    g.add(leftWall);

    const rightPillar = new THREE.Mesh(new THREE.BoxGeometry(0.04, 0.76, 0.14), this.mats.whiteChassis);
    rightPillar.position.set(-0.69, 1.30, -0.51);
    g.add(rightPillar);

    // Top gantry header canopy + status LED
    const header = new THREE.Mesh(new THREE.BoxGeometry(1.16, 0.11, 0.24), this.mats.darkSlate);
    header.position.set(-1.24, 1.66, -0.45);
    header.castShadow = true;
    g.add(header);

    this.fluentLed = new THREE.Mesh(new THREE.BoxGeometry(0.92, 0.018, 0.02), this.mats.ledNormal.clone());
    this.fluentLed.position.set(-1.24, 1.66, -0.325);
    g.add(this.fluentLed);

    // Overhead X-rail bar
    const xRail = new THREE.Mesh(new THREE.BoxGeometry(1.06, 0.045, 0.055), this.mats.brushedSteel);
    xRail.position.set(-1.24, 1.56, -0.46);
    g.add(xRail);

    // --- Deck Consumables ---
    // 27/4: 1000uL Tip Rack (with visible tips)
    const tipBase = new THREE.Mesh(new THREE.BoxGeometry(0.14, 0.075, 0.10), this.mats.whiteChassis);
    tipBase.position.set(-1.52, 0.975, -0.25);
    g.add(tipBase);
    const tipTop = new THREE.Mesh(new THREE.BoxGeometry(0.125, 0.012, 0.085), this.mats.tecanTeal);
    tipTop.position.set(-1.52, 1.015, -0.25);
    g.add(tipTop);

    // 33/4: 96-Well Nest7mm Carrier
    const nest334 = new THREE.Mesh(new THREE.BoxGeometry(0.15, 0.022, 0.105), this.mats.darkSlate);
    nest334.position.set(-1.24, 0.95, -0.18);
    g.add(nest334);

    // 33/5: 12-Channel SBS Reagent Trough (slots 1-2 water, 3-6 blue ink)
    const trough = new THREE.Mesh(new THREE.BoxGeometry(0.145, 0.042, 0.095), this.mats.whiteChassis);
    trough.position.set(-1.24, 0.96, -0.34);
    g.add(trough);
    for (let i = 0; i < 6; i++) {
      const slotMat = i < 2 ? this.mats.waterClear : this.mats.inkBlue;
      const liq = new THREE.Mesh(new THREE.BoxGeometry(0.016, 0.022, 0.078), slotMat);
      liq.position.set(-1.29 + i * 0.02, 0.975, -0.34);
      g.add(liq);
    }

    // 5-Nest Hotel Towers (Right edge of Fluent 780: 3-1 outbound & 4-1 inbound)
    for (const hz of [-0.10, -0.28]) {
      const tower = new THREE.Group();
      tower.position.set(-0.78, 0.94, hz);
      for (let lvl = 0; lvl < 4; lvl++) {
        const shelf = new THREE.Mesh(new THREE.BoxGeometry(0.145, 0.008, 0.102), this.mats.brushedSteel);
        shelf.position.y = lvl * 0.056;
        tower.add(shelf);
      }
      for (const sx of [-0.07, 0.07]) {
        const post = new THREE.Mesh(new THREE.BoxGeometry(0.012, 0.21, 0.012), this.mats.aluminum);
        post.position.set(sx, 0.10, -0.046);
        tower.add(post);
      }
      // Top highlight rim for active 3-1 / 4-1 handover level
      const rim = new THREE.Mesh(new THREE.BoxGeometry(0.15, 0.006, 0.106), this.mats.accentCyan);
      rim.position.y = 0.172;
      tower.add(rim);
      g.add(tower);
    }

    // --- Articulated Internal Arms ---
    // 1) FCA 8-Channel Arm
    this.fcaGroup = new THREE.Group();
    const fcaBar = new THREE.Mesh(new THREE.BoxGeometry(0.055, 0.07, 0.56), this.mats.whiteChassis);
    fcaBar.position.set(0, 0.18, 0.15);
    this.fcaGroup.add(fcaBar);
    this.fcaHead = new THREE.Group();
    const fcaBody = new THREE.Mesh(new THREE.BoxGeometry(0.05, 0.09, 0.12), this.mats.tecanTeal);
    this.fcaHead.add(fcaBody);
    this.fcaNeedles = [];
    for (let i = 0; i < 8; i++) {
      const needle = new THREE.Mesh(new THREE.CylinderGeometry(0.003, 0.0018, 0.085, 8), this.mats.brushedSteel);
      needle.position.set(0, -0.07, -0.042 + i * 0.012);
      const tip = new THREE.Mesh(new THREE.ConeGeometry(0.0042, 0.048, 8), this.mats.tipPlastic.clone());
      tip.rotation.x = Math.PI;
      tip.position.set(0, -0.12, -0.042 + i * 0.012);
      tip.visible = false;
      this.fcaHead.add(needle);
      this.fcaHead.add(tip);
      this.fcaNeedles.push(tip);
    }
    this.fcaGroup.add(this.fcaHead);
    g.add(this.fcaGroup);

    // 2) MCA96 96-Channel Head
    this.mcaGroup = new THREE.Group();
    const mcaBar = new THREE.Mesh(new THREE.BoxGeometry(0.048, 0.06, 0.54), this.mats.darkSlate);
    mcaBar.position.set(0, 0.19, 0.14);
    this.mcaGroup.add(mcaBar);
    this.mcaHead = new THREE.Mesh(new THREE.BoxGeometry(0.11, 0.10, 0.085), this.mats.aluminum);
    this.mcaGroup.add(this.mcaHead);
    g.add(this.mcaGroup);

    // 3) RGA Robotic Gripper Arm
    this.rgaGroup = new THREE.Group();
    const rgaBar = new THREE.Mesh(new THREE.BoxGeometry(0.045, 0.06, 0.54), this.mats.whiteChassis);
    rgaBar.position.set(0, 0.18, 0.14);
    this.rgaGroup.add(rgaBar);
    this.rgaHead = new THREE.Group();
    const rgaWrist = new THREE.Mesh(new THREE.CylinderGeometry(0.022, 0.022, 0.09, 12), this.mats.darkSlate);
    this.rgaHead.add(rgaWrist);
    for (const fx of [-0.048, 0.048]) {
      const finger = new THREE.Mesh(new THREE.BoxGeometry(0.01, 0.06, 0.025), this.mats.accentCyan);
      finger.position.set(fx, -0.055, 0);
      this.rgaHead.add(finger);
    }
    this.rgaGroup.add(this.rgaHead);
    g.add(this.rgaGroup);

    this.islandRoot.add(g);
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
    const h = 1.08;
    const yBase = 0.90;
    const corners = [
      [-1.80, -0.68],
      [1.88, -0.68],
      [-1.80, 0.56],
      [1.88, 0.56],
    ];
    for (const [cx, cz] of corners) {
      const post = new THREE.Mesh(new THREE.BoxGeometry(0.035, h, 0.035), frameMat);
      post.position.set(cx, yBase + h / 2, cz);
      this.enclosureGroup.add(post);
    }
    // Single black front cross-beam above Tecan (R72 detail)
    const frontBeam = new THREE.Mesh(new THREE.BoxGeometry(3.72, 0.04, 0.04), frameMat);
    frontBeam.position.set(0.04, yBase + h, 0.56);
    this.enclosureGroup.add(frontBeam);

    const backBeam = new THREE.Mesh(new THREE.BoxGeometry(3.72, 0.04, 0.04), frameMat);
    backBeam.position.set(0.04, yBase + h, -0.68);
    this.enclosureGroup.add(backBeam);

    const frontGlass = new THREE.Mesh(new THREE.PlaneGeometry(3.64, h - 0.08), this.mats.glass);
    frontGlass.position.set(0.04, yBase + h / 2, 0.56);
    this.enclosureGroup.add(frontGlass);

    this.islandRoot.add(this.enclosureGroup);
  }

  _parkOemRig() {
    this.proceduralFluentGroup.visible = false;
    if (!this.oemFallback) this._buildOemFallback();
    this.oemFallback.visible = true;
  }

  _buildOemFallback() {
    // Public sample: reuse the existing articulated heads in the same mounted deck frame.
    const deck = this.oemFallback = new THREE.Group();
    mountFluent(deck);
    const box = (size, pos, mat) => {
      const m = new THREE.Mesh(new THREE.BoxGeometry(...size), mat);
      m.position.set(...pos);
      deck.add(m);
    };
    box([1.52, .04, .76], [.75, -.02, -.36], this.mats.aluminum);
    box([1.52, .55, .035], [.75, .275, -.72], this.mats.whiteChassis);
    box([1.5, .045, .04], [.75, .48, -.685], this.mats.brushedSteel);
    // Reuse the A/B station symbols at the model coordinates. These marks
    // describe the reference layout only, independently of the OEM run.
    const m = this.mats;
    const repeat = (geometry, material, count, at) => {
      const symbol = new THREE.InstancedMesh(geometry, material, count);
      const pose = new THREE.Object3D();
      for (let i = 0; i < count; i++) {
        pose.position.set(...at(i));
        pose.updateMatrix();
        symbol.setMatrixAt(i, pose.matrix);
      }
      deck.add(symbol);
    };
    repeat(new THREE.BoxGeometry(.003, .0015, .68), m.brushedSteel, 30,
      i => [.025 + .05 * i, .00075, -.36]);
    box([1.48, .015, .018], [.75, .014, -.01], m.darkSlate);
    box([1.48, .007, .018], [.75, .452, -.67], m.darkSlate);
    for (const id of [...DECK_LABELS, "waste_chute"]) {
      const center = this.deckStations?.[id]?.center_m;
      if (!center) continue;
      const [x, y, z] = center;
      const cell = i => [x + (i % 12 - 5.5) * .009, -y + (Math.floor(i / 12) - 3.5) * .009];
      const grid = (radius, height, top, material) => repeat(
        new THREE.CylinderGeometry(radius, radius * .85, height, 10), material, 96, i => {
          const [cx, cz] = cell(i);
          return [cx, top - height / 2, cz];
        });
      if (id === "3-1" || id === "4-1") {
        for (const dx of [-.047, .047]) box([.006, z, .112], [x + dx, z / 2, -y], m.aluminum);
        for (let i = 0; i < 5; i++) box([.094, .006, .134], [x, z - .004 - i * .056, -y], m.brushedSteel);
      } else if (id === "waste_chute") {
        box([.128, z, .085], [x, z / 2, -y], m.darkSlate);
        box([.114, .002, .07], [x, z, -y], m.blackPlate);
      } else {
        box([.14, z, .092], [x, z / 2, -y], m.darkSlate);
        if (id === "27/4") {
          box([.128, .074, .085], [x, z + .037, -y], m.whiteChassis);
          box([.128, .009, .085], [x, z + .078, -y], m.tecanTeal);
          grid(.0035, .012, z + .094, m.tipPlastic);
        } else if (id === "33/4") {
          box([.128, .014, .085], [x, z + .007, -y], m.blackPlate);
          grid(.0034, .002, z + .015, m.aluminum);
          grid(.0027, .001, z + .0155, m.darkSlate);
        } else {
          box([.128, .033, .085], [x, z + .0165, -y], m.whiteChassis);
          repeat(new THREE.BoxGeometry(.016, .002, .074), m.aluminum, 6,
            i => [x + (i - 2.5) * .02, z + .033, -y]);
        }
      }
    }
    this.sampleFca = this.fcaHead.clone();
    this.sampleRga = this.rgaHead.clone();
    this.sampleFca.position.set(.45, .29, -.3);
    this.sampleRga.position.set(1.35, .32, -.405);
    this.sampleBridge = new THREE.Mesh(new THREE.BoxGeometry(.07, .06, .64), this.mats.darkSlate);
    this.sampleBridge.position.set(.45, .48, -.365);
    this.sampleRod = new THREE.Mesh(new THREE.BoxGeometry(.018, 1, .018), this.mats.brushedSteel);
    deck.add(this.sampleFca, this.sampleBridge, this.sampleRga, this.sampleRod);
    this.islandRoot.add(deck);
  }

  setOemTrack(track) {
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
        this.proceduralFluentGroup.visible = true;
        if (this.oemFallback) this.oemFallback.visible = false;
      }
    }
    this.oemTrack = track;
    if (!track) return;
    this.beforeOemState = { ...this.state };
    if (!this.webglReady) return;
    this.activePlate.visible = false;
    this._parkOemRig();
    const group = this.oemOverlay = new THREE.Group();
    mountFluent(group);
    this.islandRoot.add(group);
    const segments = [];
    const previous = {};
    for (const row of track.waypoints) {
      const points = row.path.map(p => deckPoint(p.mapped_xyz_mm));
      if (points.length === 1 && previous[row.arm]) points.unshift(previous[row.arm]);
      for (let i = 1; i < points.length; i++) segments.push(points[i - 1], points[i]);
      previous[row.arm] = points.at(-1);
    }
    const overlay = { transparent: true, depthWrite: false, depthTest: false, toneMapped: false };
    const line = new THREE.LineSegments(new THREE.BufferGeometry().setFromPoints(segments),
      new THREE.LineBasicMaterial({ ...overlay, color: 0x53edff, opacity: .87 }));
    line.name = "ULF_Plan";
    line.renderOrder = 60;
    group.add(line);
    // Give the line a visible translucent core even on platforms limited to 1 px GL lines.
    const up = new THREE.Vector3(0, 1, 0);
    const glow = new THREE.InstancedMesh(new THREE.CylinderGeometry(.0026, .0026, 1, 8),
      new THREE.MeshBasicMaterial({ ...overlay, color: 0x00dbff, opacity: .37 }), segments.length / 2);
    const segment = new THREE.Object3D();
    for (let i = 0; i < segments.length; i += 2) {
      const a = segments[i], b = segments[i + 1];
      const dir = b.clone().sub(a);
      segment.position.lerpVectors(a, b, .5);
      segment.scale.y = dir.length();
      segment.quaternion.setFromUnitVectors(up, dir.normalize());
      segment.updateMatrix();
      glow.setMatrixAt(i / 2, segment.matrix);
    }
    glow.renderOrder = 59;
    group.add(glow);
    const marker = (geometry, color, opacity, order) => {
      const mesh = new THREE.Mesh(geometry, new THREE.MeshBasicMaterial({ ...overlay, color, opacity, side: THREE.DoubleSide }));
      mesh.renderOrder = order;
      group.add(mesh);
      return mesh;
    };
    // Use just the reported dispense endpoints, never extrapolate the rest of the plate.
    if (track.instrument_model === "780") {
      for (const row of track.waypoints.filter(w => w.action === "Dispense" && w.well)) {
        const well = marker(new THREE.SphereGeometry(.0032, 12, 8), 0x067197, 1, 62);
        well.name = "Dispense_" + row.well;
        well.position.copy(deckPoint(row.mapped_xyz_mm));
      }
    }
    this.oemRing = marker(new THREE.RingGeometry(.022, .026, 64), 0xffbe50, 1, 63);
    this.oemRing.rotation.x = -Math.PI / 2;
    this.oemHalo = marker(new THREE.RingGeometry(.009, .037, 64), 0xffbb47, .19, 61);
    this.oemHalo.rotation.x = -Math.PI / 2;
    // The trace identifies MCA384. Do not drive a different CAD head (MCA96).
    this.oemMca = marker(new THREE.OctahedronGeometry(.011), 0x87c7ff, .95, 62);
    this.oemMca.visible = false;
    this.oemDot = marker(new THREE.SphereGeometry(.005, 16, 12), 0xffffff, 1, 65);
    this.oemDotGlow = marker(new THREE.SphereGeometry(.009, 16, 12), 0x00b6fc, .53, 64);
  }

  _driveOemFrame(frame) {
    const { positions, mapped, target } = frame;
    this.oemMca.visible = Boolean(positions.MCA384);
    if (positions.MCA384) this.oemMca.position.copy(deckPoint(positions.MCA384.xyz));
    this.oemRing.visible = this.oemHalo.visible = frame.index >= 0;
    this.oemRing.position.copy(deckPoint(target.mapped_xyz_mm));
    this.oemHalo.position.copy(this.oemRing.position);
    this.oemDot.position.copy(deckPoint(mapped));
    this.oemDotGlow.position.copy(this.oemDot.position);
    // Seeking backwards clears poses for arms without reports at the chosen time.
    this.sampleRod.visible = Boolean(positions.FCA);
    if (!positions.FCA) {
      this.sampleFca.position.set(.45, .29, -.3);
      this.sampleBridge.position.x = .45;
      this.sampleFca.children.forEach((child, j) => { if (j > 0 && j % 2 === 0) child.visible = false; });
    } else {
      const p = deckPoint(positions.FCA.xyz);
      const active = (positions.FCA.channel || 1) - 1;
      const head = this.sampleFca;
      head.position.set(p.x, p.y + .144, p.z + .042 - active * .012);
      head.children.forEach((child, j) => { if (j > 0 && j % 2 === 0) child.visible = j / 2 - 1 === active; });
      this.sampleBridge.position.x = p.x;
      this.sampleRod.position.set(p.x, (.48 + head.position.y) / 2, head.position.z);
      this.sampleRod.scale.y = Math.abs(.48 - head.position.y);
    }
    if (positions.RGA) {
      const p = deckPoint(positions.RGA.xyz);
      this.sampleRga.position.set(p.x, p.y + .085, p.z);
    } else this.sampleRga.position.set(1.35, .32, -.405);
  }

  _buildLabels() {
    this.labelEls = {};
    this.labelsLayer.innerHTML = "";
    for (const [id, info] of Object.entries(STATION_COORDS)) {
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
    const p = presetId === "fluent_deck" && this.oemTrack
      ? { id: "fluent_deck", pos: [-2.40, 1.45, .10], target: [-1.44, 1.065, -.094] }
      : CAMERA_PRESETS[presetId] || CAMERA_PRESETS.overview;
    this.dirty = true;
    this.activePreset = p.id;
    this.userOrbited = false;
    if (!this.webglReady) return;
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

    // Smooth camera preset transition
    if (this._camLerp && !this.cameraLocked) {
      const progress = (performance.now() - this._camLerp.startTime) / 480;
      const k = smoothstep(progress);
      this.camera.position.lerpVectors(this._camLerp.fromPos, this._camLerp.toPos, k);
      this.controls.target.lerpVectors(this._camLerp.fromTgt, this._camLerp.toTgt, k);
      if (progress >= 1) this._camLerp = null;
    }

    if (this.oemTrack) {
      this._updateLabels();
      return;
    }
    // Snap paused seeks to the requested pose without advancing camera interpolation.
    if (!s.isPlaying) dt = 0.2;
    // 1) Fluent FCA / MCA96 / RGA
    this.fcaGroup.position.x = lerp(this.fcaGroup.position.x, s.fcaPos.x, dt * 7);
    this.fcaHead.position.y = lerp(this.fcaHead.position.y, s.fcaPos.y, dt * 7);
    this.fcaHead.position.z = lerp(this.fcaHead.position.z, s.fcaPos.z, dt * 7);
    for (const tip of this.fcaNeedles) {
      tip.visible = Boolean(s.fcaTipsLoaded);
      if (s.fcaLiquidColor) tip.material.color.setHex(s.fcaLiquidColor);
      else tip.material.color.setHex(0xe2e8f0);
    }

    this.mcaGroup.position.x = lerp(this.mcaGroup.position.x, s.mcaPos.x, dt * 6);
    this.mcaHead.position.y = lerp(this.mcaHead.position.y, s.mcaPos.y, dt * 6);
    this.mcaHead.position.z = lerp(this.mcaHead.position.z, s.mcaPos.z, dt * 6);

    this.rgaGroup.position.x = lerp(this.rgaGroup.position.x, s.rgaPos.x, dt * 7);
    this.rgaHead.position.y = lerp(this.rgaHead.position.y, s.rgaPos.y, dt * 7);
    this.rgaHead.position.z = lerp(this.rgaHead.position.z, s.rgaPos.z, dt * 7);

    // 2) 7th-Axis Rail + Hans 6-Axis Arm analytical reach
    this.railCarriage.position.x = lerp(this.railCarriage.position.x, clamp(s.railX, -0.58, 1.32), dt * 6);
    const dx = s.armTarget.x - this.railCarriage.position.x;
    const dz = s.armTarget.z - this.railCarriage.position.z;
    const dist = Math.hypot(dx, dz);
    const yaw = Math.atan2(dx, dz);
    this.armJ1.rotation.y = lerp(this.armJ1.rotation.y, yaw, dt * 7);
    const reachTilt = s.armSafePark ? -0.15 : clamp(dist * 0.85, 0.12, 0.92);
    this.armJ2.rotation.x = lerp(this.armJ2.rotation.x, reachTilt, dt * 7);
    this.armJ3.rotation.x = lerp(this.armJ3.rotation.x, s.armSafePark ? 1.35 : clamp(1.45 - dist * 0.5, 0.45, 1.45), dt * 7);
    this.armWrist.rotation.x = -(this.armJ2.rotation.x + this.armJ3.rotation.x) + Math.PI * 0.5;

    // 3) Turntable
    const targetRad = (s.turntableAngle * Math.PI) / 180;
    this.turntableRotor.rotation.y = lerp(this.turntableRotor.rotation.y, targetRad, dt * 7);

    // 4) Infinite 200 PRO tray & LED (scan beam driven deterministically from timelineTimeSec)
    const trayZ = lerp(0.06, 0.25, s.readerTrayOpen);
    this.readerTray.position.z = lerp(this.readerTray.position.z, trayZ, dt * 6);
    this.readerScanBeam.visible = Boolean(s.readerScanning);
    if (s.readerScanning) {
      this.readerScanBeam.position.x = Math.sin((Number(s.timelineTimeSec) || 0) * 5.0) * 0.05;
    }
    this.readerLed.material.color.setHex(s.readerFault ? 0xef4444 : (s.readerScanning ? 0x38bdf8 : 0x10b981));
    this.readerLed.material.emissive.setHex(s.readerFault ? 0xef4444 : (s.readerScanning ? 0x0284c7 : 0x10b981));

    // 5) Hettich Centrifuge & Gantry (deterministic rotation tied to timelineTimeSec; freezes when paused)
    this.centrifugeLidPivot.rotation.x = lerp(this.centrifugeLidPivot.rotation.x, -s.centrifugeLidOpen * 1.25, dt * 5);
    if (s.centrifugeSpin) this.centrifugeRotor.rotation.y = (Number(s.timelineTimeSec) || 0) * 12.0;
    this.centrifugeGantryHead.position.y = lerp(this.centrifugeGantryHead.position.y, 0.50 - s.centrifugeGantryZ * 0.16, dt * 6);

    // 6) Brooks XPeel (deterministic spool tied to timelineTimeSec; freezes when paused)
    if (s.xpeelActive) this.xpeelSpool.rotation.z = (Number(s.timelineTimeSec) || 0) * 4.5;
    this.xpeelStage.position.x = lerp(this.xpeelStage.position.x, s.xpeelActive ? 0.02 : -0.08, dt * 5);

    // 7) Active Microplate positioning
    if (s.armHoldPlate) {
      const worldTip = new THREE.Vector3();
      this.armGripperTip.getWorldPosition(worldTip);
      this.activePlate.position.lerp(worldTip, clamp(dt * 12, 0, 1));
      this.activePlate.rotation.y = this.armJ1.rotation.y;
    } else if (s.rgaHoldPlate) {
      this.activePlate.position.set(
        this.rgaGroup.position.x,
        this.rgaHead.position.y - 0.085,
        this.rgaHead.position.z
      );
      this.activePlate.rotation.y = 0;
    } else {
      this.activePlate.position.x = lerp(this.activePlate.position.x, s.platePos.x, dt * 9);
      this.activePlate.position.y = lerp(this.activePlate.position.y, s.platePos.y, dt * 9);
      this.activePlate.position.z = lerp(this.activePlate.position.z, s.platePos.z, dt * 9);
      this.activePlate.rotation.y = lerp(this.activePlate.rotation.y, s.plateRotY, dt * 9);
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
      const visible = labelsForPreset(this.activePreset);
      const placed = [];
      for (const [id, info] of Object.entries(STATION_COORDS)) {
        const el = this.labelEls[id];
        if (!el) continue;
        const onDeck = this.oemTrack && this.activePreset === "fluent_deck";
        if (DECK_LABELS.includes(id)) {
          const label = onDeck && this.oemTrack.instrument_model === "780" ? "模型 " + id : id;
          if (el.textContent !== label) el.textContent = label;
        }
        const center = onDeck && this.deckStations?.[id]?.center_m;
        if (center && DECK_LABELS.includes(id)) {
          v.set(center[0], center[2], -center[1]).applyMatrix4(this.oemOverlay.matrixWorld);
        } else {
          v.set(info.x, info.y + 0.10, info.z);
        }
        v.project(this.camera);
        if (!visible.includes(id) || Math.abs(v.z) > 1 || Math.abs(v.x) > 1 || Math.abs(v.y) > 1) {
          el.style.display = "none";
        } else {
          // In this close-up the plate and trough are almost collinear. Keep
          // the plate label clear of the target ring over the trough behind it.
          const pxOff = onDeck ? { dx: id === "33/4" ? -42 : 0, dy: 36 }
            : LABEL_SCREEN_OFFSET_PX[id] || { dx: 0, dy: 0 };
          el.style.display = "block";
          const half = el.offsetWidth / 2 + 3;
          const x = clamp((v.x * 0.5 + 0.5) * w + pxOff.dx, half, w - half);
          let y = (0.5 - v.y * 0.5) * h + pxOff.dy;
          const gap = el.offsetHeight + 4;
          while (placed.some(p => Math.abs(x - p.x) < half + p.half && Math.abs(y - p.y) < gap)) y -= gap;
          if (y < gap || y > h - 55 ||
              (this.oemTrack && x - half < 370 && y < 237) ||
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
        const map = ([x,y]) => [w * (.08 + .84 * x / 1450), h * (.85 - .47 * y / 700)];
        ctx.fillText("WebGL 不可用 · 仅显示 XY 投影", 18, h - 65);
        ctx.strokeStyle = "#48e6fa";
        ctx.beginPath();
        for (const row of this.oemTrack.waypoints) {
          for (const p of row.path) ctx.lineTo(...map(p.mapped_xyz_mm));
        }
        ctx.stroke();
        ctx.fillStyle = "#ffbe50";
        ctx.beginPath();
        ctx.arc(...map(this.state.oemFrame.mapped), 6, 0, Math.PI * 2);
        ctx.fill();
        this._animFrame = requestAnimationFrame(draw);
        return;
      }
      ctx.fillText("MetaBioFab D28 Unified 780 — 2D Schematic Fallback (WebGL Disabled)", 18, 28);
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
