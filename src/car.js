import * as THREE from 'three';

export const CAR_PARAMS = {
  maxSpeed: 38,
  maxReverse: 8,
  accel: 18,
  brakeAccel: 24,
  drag: 0.45,
  rollResist: 1.4,
  grip: 8.0,
  handbrakeGrip: 1.1,
  maxSteer: 0.62,
  steerSpeedDrop: 0.045,
  wheelbase: 2.7,
  track: 1.7,
  driftBoost: 1.7,
  wheelRadius: 0.35,
};

export function buildCarMesh() {
  const car = new THREE.Group();
  const bodyMat = new THREE.MeshLambertMaterial({ color: 0xc0392b });
  const darkMat = new THREE.MeshLambertMaterial({ color: 0x17191d });
  const glassMat = new THREE.MeshLambertMaterial({ color: 0x9fd8ef, emissive: 0x1c3a4a });
  const hubMat = new THREE.MeshLambertMaterial({ color: 0xb8bcc4 });
  const lightMat = new THREE.MeshLambertMaterial({ color: 0xfff6c0, emissive: 0x998833 });
  const tailMat = new THREE.MeshLambertMaterial({ color: 0x881111, emissive: 0x550000 });

  const body = new THREE.Mesh(new THREE.BoxGeometry(1.8, 0.55, 4.2), bodyMat);
  body.position.y = 0.62;
  car.add(body);
  const nose = new THREE.Mesh(new THREE.BoxGeometry(1.7, 0.32, 0.6), bodyMat);
  nose.position.set(0, 0.52, 2.0);
  car.add(nose);
  const cabin = new THREE.Mesh(new THREE.BoxGeometry(1.6, 0.55, 2.0), glassMat);
  cabin.position.set(0, 1.16, -0.3);
  car.add(cabin);
  const roof = new THREE.Mesh(new THREE.BoxGeometry(1.62, 0.08, 2.05), bodyMat);
  roof.position.set(0, 1.46, -0.3);
  car.add(roof);
  for (const sx of [-0.6, 0.6]) {
    const hl = new THREE.Mesh(new THREE.BoxGeometry(0.35, 0.15, 0.08), lightMat);
    hl.position.set(sx, 0.66, 2.31);
    car.add(hl);
    const tl = new THREE.Mesh(new THREE.BoxGeometry(0.35, 0.12, 0.08), tailMat);
    tl.position.set(sx, 0.72, -2.11);
    car.add(tl);
  }

  const wheels = [];
  const tireGeo = new THREE.CylinderGeometry(CAR_PARAMS.wheelRadius, CAR_PARAMS.wheelRadius, 0.3, 14);
  const hubGeo = new THREE.CylinderGeometry(0.16, 0.16, 0.32, 8);
  for (const [sx, sz, front] of [[-0.85, 1.4, true], [0.85, 1.4, true], [-0.85, -1.4, false], [0.85, -1.4, false]]) {
    const steerG = new THREE.Group();
    steerG.position.set(sx, CAR_PARAMS.wheelRadius, sz);
    const spinG = new THREE.Group();
    const tire = new THREE.Mesh(tireGeo, darkMat);
    tire.rotation.z = Math.PI / 2;
    const hub = new THREE.Mesh(hubGeo, hubMat);
    hub.rotation.z = Math.PI / 2;
    spinG.add(tire);
    spinG.add(hub);
    steerG.add(spinG);
    car.add(steerG);
    wheels.push({ steer: front ? steerG : null, spin: spinG, radius: CAR_PARAMS.wheelRadius });
  }
  car.userData.wheels = wheels;
  return car;
}

export class CarSim {
  constructor(params = {}) {
    this.p = { ...CAR_PARAMS, ...params };
    this.reset(0, 0, 0);
  }

  reset(x, z, heading = 0) {
    this.x = x;
    this.z = z;
    this.heading = heading;
    this.vx = 0;
    this.vz = 0;
    this.y = 0;
    this.pitch = 0;
    this.roll = 0;
  }

  get speed() {
    const fx = Math.sin(this.heading);
    const fz = Math.cos(this.heading);
    return this.vx * fx + this.vz * fz;
  }

  update(dt, input, heightAt, bounds) {
    const p = this.p;
    const fx = Math.sin(this.heading);
    const fz = Math.cos(this.heading);
    const rx = -fz;
    const rz = fx;
    let vF = this.vx * fx + this.vz * fz;
    let vL = this.vx * rx + this.vz * rz;
    const throttle = input.throttle || 0;
    const steer = input.steer || 0;
    const hb = !!input.handbrake;
    if (throttle > 0) {
      vF += throttle * p.accel * dt;
    } else if (throttle < 0) {
      if (vF > 0.5) vF -= p.brakeAccel * dt;
      else vF = Math.max(vF - p.accel * 0.6 * dt, -p.maxReverse);
    }
    vF -= vF * p.drag * dt;
    vF -= Math.sign(vF) * Math.min(Math.abs(vF), p.rollResist * dt);
    vF = Math.max(-p.maxReverse, Math.min(p.maxSpeed, vF));
    const steerAngle = steer * p.maxSteer / (1 + Math.abs(vF) * p.steerSpeedDrop);
    const grip = hb ? p.handbrakeGrip : p.grip;
    vL *= Math.exp(-grip * dt);
    const boost = hb ? p.driftBoost : 1;
    this.heading += (vF / p.wheelbase) * Math.tan(steerAngle) * boost * dt;
    const nfx = Math.sin(this.heading);
    const nfz = Math.cos(this.heading);
    const nrx = -nfz;
    const nrz = nfx;
    this.vx = nfx * vF + nrx * vL;
    this.vz = nfz * vF + nrz * vL;
    this.x += this.vx * dt;
    this.z += this.vz * dt;
    if (bounds) {
      const m = bounds.margin ?? 3;
      if (this.x < bounds.minX + m) { this.x = bounds.minX + m; if (this.vx < 0) this.vx = 0; }
      if (this.x > bounds.maxX - m) { this.x = bounds.maxX - m; if (this.vx > 0) this.vx = 0; }
      if (this.z < bounds.minZ + m) { this.z = bounds.minZ + m; if (this.vz < 0) this.vz = 0; }
      if (this.z > bounds.maxZ - m) { this.z = bounds.maxZ - m; if (this.vz > 0) this.vz = 0; }
    }
    const hC = heightAt(this.x, this.z);
    const hF = heightAt(this.x + nfx * p.wheelbase * 0.5, this.z + nfz * p.wheelbase * 0.5);
    const hB = heightAt(this.x - nfx * p.wheelbase * 0.5, this.z - nfz * p.wheelbase * 0.5);
    const hL = heightAt(this.x - nrx * p.track * 0.5, this.z - nrz * p.track * 0.5);
    const hR = heightAt(this.x + nrx * p.track * 0.5, this.z + nrz * p.track * 0.5);
    this.y = hC;
    this.pitch = Math.atan2(hB - hF, p.wheelbase);
    this.roll = Math.atan2(hL - hR, p.track);
    return this;
  }
}
