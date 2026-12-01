import { type ReactNode } from "react";
import { MessageCircle } from "lucide-react";

export const sampleSurvey = {
  title: "岬の展望エリア 来訪者ヒアリング（架空）",
  purpose:
    "来訪者の体験から、観光地の魅力と快適性の課題を把握し、環境整備の改善に役立てる。",
  collection_targets:
    "景観への評価、清掃状況、騒音、案内の分かりやすさ、場所、改善要望",
  reference_material:
    "既存分類の例：景観・清掃・騒音・案内・その他。特定できない場所は推測せず確認する。",
};
export function Badge({
  children,
  kind = "neutral",
}: {
  children: ReactNode;
  kind?: string;
}) {
  return <span className={"badge " + kind}>{children}</span>;
}
export function Empty({ title, children }: { title: string; children?: ReactNode }) {
  return (
    <div className="empty">
      <MessageCircle size={28} />
      <h3>{title}</h3>
      <p>{children}</p>
    </div>
  );
}
export function StatCard({
  label,
  value,
  unit,
  icon,
  accent = false,
}: {
  label: string;
  value: number;
  unit: string;
  icon: ReactNode;
  accent?: boolean;
}) {
  return (
    <div className={"stat-card " + (accent ? "accent" : "")}>
      <div className="stat-top">
        <span>{label}</span>
        {icon}
      </div>
      <div className="stat-number">
        {value.toLocaleString()}
        <span>{unit}</span>
      </div>
    </div>
  );
}

export type Common = {
  busy: boolean;
  run: (task: () => Promise<void>) => Promise<void>;
  refresh: () => Promise<void>;
};
