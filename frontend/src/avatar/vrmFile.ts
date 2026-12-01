/** Inspect the embedded GLB before a loader or renderer sees user-selected data. */
export const MAX_VRM_BYTES = 50 * 1024 * 1024;
const MAX_JSON_BYTES = 4 * 1024 * 1024;
export interface LocalVRM {
  bytes: ArrayBuffer;
  metadata: {
    name: string;
    authors: string[];
    copyrightInformation: string;
    licenseUrl: string;
    otherLicenseUrl: string;
    creditNotation: string;
    avatarPermission: string;
    commercialUsage: string;
    modification: string;
    thirdPartyLicenses: string;
  };
}

function boundedText(value: unknown, limit = 500): string {
  return typeof value === 'string' ? value.slice(0, limit) : '';
}

export async function inspectLocalVRM(file: File): Promise<LocalVRM> {
  if (!file.name.toLowerCase().endsWith('.vrm')) throw new Error('VRM 1.0形式の .vrm ファイルを選択してください。');
  if (file.size > MAX_VRM_BYTES) throw new Error('この画面では50MB以下のVRMを利用できます。軽量なモデルを選択してください。');
  if (file.size < 20) throw new Error('VRMファイルの内容を確認できません。');
  const bytes = await file.arrayBuffer();
  const view = new DataView(bytes);
  if (view.getUint32(0, true) !== 0x46546c67 || view.getUint32(4, true) !== 2 || view.getUint32(8, true) !== bytes.byteLength) {
    throw new Error('埋め込み形式のVRM 1.0（GLB）を選択してください。');
  }
  const length = view.getUint32(12, true);
  if (view.getUint32(16, true) !== 0x4e4f534a || length > MAX_JSON_BYTES || length + 20 > bytes.byteLength) {
    throw new Error('VRMの定義を読み取れません。ファイル形式を確認してください。');
  }
  let document: Record<string, any>;
  try { document = JSON.parse(new TextDecoder().decode(new Uint8Array(bytes, 20, length))); }
  catch { throw new Error('VRMの定義を読み取れません。'); }
  if (!document || Array.isArray(document) || typeof document !== 'object') throw new Error('VRMの定義を読み取れません。');
  const vrm = document.extensions?.VRMC_vrm;
  if (!vrm || vrm.specVersion !== '1.0') throw new Error('この画面はVRM 1.0に対応しています。VRM 0.xは変換後に選択してください。');
  if ((document.nodes?.length ?? 0) > 1500 || (document.meshes?.length ?? 0) > 200 || (document.textures?.length ?? 0) > 64) {
    throw new Error('モデルの構成が大きいため読み込みを停止しました。軽量なVRMを選択してください。');
  }
  const inspect = (item: unknown, depth = 0) => {
    if (depth > 30) throw new Error('VRMの定義が複雑なため読み込みを停止しました。');
    if (item && typeof item === 'object') {
      for (const [key, child] of Object.entries(item)) {
        if (key === 'uri' && (typeof child !== 'string' || !/^data:(?:application\/(?:octet-stream|gltf-buffer)|image\/(?:png|jpeg|webp));base64,/i.test(child))) {
          throw new Error('外部ファイルを参照するVRMは読み込めません。画像などを埋め込んだモデルを選択してください。');
        }
        inspect(child, depth + 1);
      }
    }
  };
  inspect(document);
  const meta = vrm.meta;
  if (!meta || !Array.isArray(meta.authors) || !meta.authors.length || typeof meta.licenseUrl !== 'string' || !meta.licenseUrl.trim()) {
    throw new Error('モデルの作者・ライセンス情報を確認できません。使用条件を記載したVRM 1.0を選択してください。');
  }
  if (meta.licenseUrl !== 'https://vrm.dev/licenses/1.0/') throw new Error('VRM 1.0の標準ライセンスURLを確認できません。配布元で形式と利用条件を確認してください。');
  if (typeof meta.name !== 'string' || !meta.name.trim() || meta.authors.length > 64 || meta.authors.some((value: unknown) => typeof value !== 'string' || !value.trim())) {
    throw new Error('VRMの名称・作者情報の形式を確認してください。');
  }
  return { bytes, metadata: {
    name: boundedText(meta.name, 160) || '名称未設定のVRM',
    authors: meta.authors.map((v: string) => v.slice(0, 500)), copyrightInformation: boundedText(meta.copyrightInformation, 2000),
    licenseUrl: boundedText(meta.licenseUrl, 2000), otherLicenseUrl: boundedText(meta.otherLicenseUrl, 2000),
    creditNotation: boundedText(meta.creditNotation), avatarPermission: boundedText(meta.avatarPermission),
    commercialUsage: boundedText(meta.commercialUsage), modification: boundedText(meta.modification),
    thirdPartyLicenses: boundedText(meta.thirdPartyLicenses, 8000),
  } };
}
