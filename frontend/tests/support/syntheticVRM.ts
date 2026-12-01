/** Entirely original test geometry. No downloaded avatar or licensed model is bundled. */
export function syntheticVRM(options: { name?: string; external?: boolean; version?: string } = {}): Buffer {
  const positions = new Float32Array([
    -.3, 0, -.15, .3, 0, -.15, .3, 1.7, -.15, -.3, 1.7, -.15,
    -.3, 0, .15, .3, 0, .15, .3, 1.7, .15, -.3, 1.7, .15,
  ]);
  const indices = new Uint16Array([0,2,1,0,3,2,4,5,6,4,6,7,0,1,5,0,5,4,3,7,6,3,6,2,1,2,6,1,6,5,0,4,7,0,7,3]);
  const pieces = [Buffer.from(positions.buffer), Buffer.from(indices.buffer)];
  const bufferViews: object[] = [{ buffer: 0, byteOffset: 0, byteLength: positions.byteLength }, { buffer: 0, byteOffset: positions.byteLength, byteLength: indices.byteLength }];
  const accessors: object[] = [
    { bufferView: 0, componentType: 5126, count: 8, type: 'VEC3', min: [-.3,0,-.15], max: [.3,1.7,.15] },
    { bufferView: 1, componentType: 5123, count: indices.length, type: 'SCALAR' },
  ];
  const targets: object[] = [];
  const preset: Record<string, unknown> = {};
  for (const [index, expression] of ['aa','ih','ou','ee','oh'].entries()) {
    const deltas = new Float32Array(positions.length);
    for (let v = 0; v < 8; v++) deltas[v * 3 + 2] = v >= 6 ? 0.02 + index * 0.005 : 0;
    const offset = pieces.reduce((sum,b) => sum + b.length,0);
    const viewIndex = bufferViews.length;
    bufferViews.push({ buffer: 0, byteOffset: offset, byteLength: deltas.byteLength }); pieces.push(Buffer.from(deltas.buffer));
    accessors.push({ bufferView: viewIndex, componentType: 5126, count: 8, type: 'VEC3', min:[0,0,0], max:[0,0,.05] });
    targets.push({ POSITION: accessors.length - 1 });
    preset[expression] = { morphTargetBinds: [{ node: 17, index, weight: 1 }], isBinary: false };
  }
  const nodes = [
    { name:'root', children:[1,17] }, { name:'hips',translation:[0,.8,0],children:[2,5,8] },
    { name:'spine',translation:[0,.3,0],children:[3,11,14] }, { name:'neck',translation:[0,.3,0],children:[4] },
    { name:'head',translation:[0,.15,0] }, { name:'leftUpperLeg',translation:[-.1,-.1,0],children:[6] },
    { name:'leftLowerLeg',translation:[0,-.35,0],children:[7] }, { name:'leftFoot',translation:[0,-.3,.05] },
    { name:'rightUpperLeg',translation:[.1,-.1,0],children:[9] }, { name:'rightLowerLeg',translation:[0,-.35,0],children:[10] },
    { name:'rightFoot',translation:[0,-.3,.05] }, { name:'leftUpperArm',translation:[-.2,.2,0],children:[12] },
    { name:'leftLowerArm',translation:[-.25,0,0],children:[13] }, { name:'leftHand',translation:[-.2,0,0] },
    { name:'rightUpperArm',translation:[.2,.2,0],children:[15] }, { name:'rightLowerArm',translation:[.25,0,0],children:[16] },
    { name:'rightHand',translation:[.2,0,0] }, { name:'Original synthetic test shape',mesh:0 },
  ];
  const humanBones = Object.fromEntries(nodes.slice(1,17).map((node,index) => [node.name,{ node:index + 1 }]));
  const binary = Buffer.concat(pieces);
  const document = {
    asset:{ version:'2.0', generator:'Regional Dialogue Platform original synthetic VRM test fixture' },
    scene:0,scenes:[{nodes:[0]}],nodes,
    buffers:[{byteLength:binary.length}],bufferViews,accessors,
    meshes:[{primitives:[{attributes:{POSITION:0},indices:1,material:0,targets}],weights:[0,0,0,0,0]}],
    materials:[{pbrMetallicRoughness:{baseColorFactor:[.35,.65,.5,1],metallicFactor:0,roughnessFactor:.8},doubleSided:true}],
    images:options.external ? [{uri:'https://not-used.invalid/external-image.png'}] : [],
    extensionsUsed:['VRMC_vrm'],extensions:{VRMC_vrm:{specVersion:options.version ?? '1.0',
      meta:{name:options.name ?? '架空・VRM1読込確認（独自テスト形状）',authors:['Synthetic fixture'],licenseUrl:'https://vrm.dev/licenses/1.0/',otherLicenseUrl:'https://creativecommons.org/publicdomain/zero/1.0/',
        avatarPermission:'everyone',commercialUsage:'corporation',creditNotation:'unnecessary',modification:'allowModificationRedistribution',allowRedistribution:true},
      humanoid:{humanBones},expressions:{preset},
    }},
  };
  const json = Buffer.from(JSON.stringify(document));
  const padded = Buffer.concat([json,Buffer.alloc((4-json.length%4)%4,0x20)]);
  const header = Buffer.alloc(20);header.writeUInt32LE(0x46546c67,0);header.writeUInt32LE(2,4);header.writeUInt32LE(20+padded.length+8+binary.length,8);header.writeUInt32LE(padded.length,12);header.writeUInt32LE(0x4e4f534a,16);
  const binHeader = Buffer.alloc(8);binHeader.writeUInt32LE(binary.length,0);binHeader.writeUInt32LE(0x004e4942,4);
  return Buffer.concat([header,padded,binHeader,binary]);
}
