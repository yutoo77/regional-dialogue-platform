import type { Dispatch, ReactNode, SetStateAction } from "react";
import {
  statusLabel,
  sentimentLabel,
  observationKindLabel,
  informationTypeLabel,
  type Candidate,
  type Message,
  type Schema,
} from "../api";
import ConfirmationEditor from "./ConfirmationEditor";

/** The ordinary review fields stay separate from persistence and navigation. */
export default function ReviewFields({
  draft,
  base,
  candidates,
  schema,
  messages,
  locked,
  statusLocked,
  note,
  update,
  setDraft,
  setNote,
  actions,
}: {
  draft: Candidate;
  base: Candidate | null;
  candidates: Candidate[];
  schema?: Schema;
  messages: Message[];
  locked: boolean;
  statusLocked: boolean;
  note: string;
  update: (key: keyof Candidate, value: unknown) => void;
  setDraft: Dispatch<SetStateAction<Candidate | null>>;
  setNote: (value: string) => void;
  actions: ReactNode;
}) {
  const fields = schema?.fields ?? [];
  const points = draft.confirmation_points ?? [];
  const confirmationEditor = <ConfirmationEditor
    points={points}
    messages={messages}
    disabled={locked}
    onChange={(next) => update("confirmation_points", next)}
  />;
  const locationChanged = (draft.location_label || null) !== (base?.location_label || null);
  const memo = <label>
    確認メモ
    {locationChanged && <span className="optional">場所ラベルを変えた理由を入力してください</span>}
    <textarea rows={2} value={note} aria-required={locationChanged} onChange={event => setNote(event.target.value)}/>
  </label>;
  return (
    <fieldset className="review-edit-fields" disabled={locked}>
      <label>
        意見のまとめ
        <textarea
          rows={3}
          value={draft.summary}
          onChange={(event) => update("summary", event.target.value)}
        />
      </label>
      <details className="review-extra review-organize">
        <summary>分類・確認状態</summary>
        <div className="two-columns">
          <label>
            場所
            <input
              value={draft.location ?? ""}
              onChange={(event) => update("location", event.target.value)}
              placeholder="不明の場合は空欄"
            />
          </label>
          <label>
            分類
            <select
              value={draft.category}
              onChange={(event) => update("category", event.target.value)}
            >
              {[...new Set([...(schema?.categories ?? []), draft.category])].map(
                (value) => (
                  <option key={value}>{value}</option>
                ),
              )}
            </select>
          </label>
        </div>
        <label className="review-status-setting">
          確認状態
          <select aria-label="確認状態" disabled={statusLocked} value={draft.status} onChange={event => update("status", event.target.value)}>
            {Object.entries(statusLabel).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
          </select>
        </label>
        {(draft.status === "on_hold" || draft.status === "rejected") && <p className="review-warning">
          {statusLabel[draft.status]}の意見は集計から外れます。
        </p>}
        {memo}
        <details className="review-extra review-confirmation-points">
          <summary>確認事項{points.length ? " " + points.length + " 件" : ""}</summary>
          {confirmationEditor}
        </details>
        <details className="review-extra">
          <summary>発言の種類</summary>
          <label>
            発言の種類
            <select value={draft.kind || ""} onChange={(event) => update("kind", event.target.value)}>
              {!draft.kind && <option value="" disabled>自動整理した種類を維持</option>}
              {draft.kind && !observationKindLabel[draft.kind] && <option value={draft.kind}>{draft.kind}</option>}
              {Object.entries(observationKindLabel).map(([value, label]) => <option value={value} key={value}>{label}</option>)}
            </select>
          </label>
          {draft.information_type && <p>現在の集計では「{informationTypeLabel[draft.information_type] || draft.information_type}」に含まれます。</p>}
        </details>
        <details className="review-extra">
          <summary>
            共通の場所ラベルを設定
            {draft.location_label ? `：${draft.location_label}` : ""}
          </summary>
          <label>
            共通の場所ラベル（担当者確認）
            <input
              aria-label="共通の場所ラベル"
              list="review-location-labels"
              maxLength={100}
              value={draft.location_label ?? ""}
              onChange={(event) => update("location_label", event.target.value)}
              placeholder="例：展望台・ベンチエリア"
            />
          </label>
          <datalist id="review-location-labels">
            {[
              ...new Set(
                candidates
                  .map((item) => item.location_label)
                  .filter((value): value is string => !!value),
              ),
            ]
              .sort()
              .map((value) => (
                <option key={value}>{value}</option>
              ))}
          </datalist>
          <p>
            別の表記が同じ場所を指すと確認できたときに使います。
          </p>
        </details>
        {!!draft.attributes?.length && <details className="review-extra review-attributes"><summary>出来事の属性</summary>
          <p>場所・時刻・数量など、発言から読み取った内容です。</p>
          {draft.attributes.map((attribute, index) => <div className="review-attribute" key={attribute.name + index}>
            <strong>{attribute.label}</strong><p>元の表現：{attribute.raw_text}</p>
            <label>整理した値<input aria-label={`${attribute.label}の整理した値`} value={String(attribute.value)} onChange={event => {
              const next = [...draft.attributes!];
              next[index] = { ...attribute, value: typeof attribute.value === 'number' && event.target.value.trim() && Number.isFinite(Number(event.target.value)) ? Number(event.target.value) : typeof attribute.value === 'boolean' ? event.target.value === 'true' : event.target.value };
              update('attributes', next);
            }} /></label>
            <label><input type="checkbox" checked={attribute.approximate} onChange={event => { const next = [...draft.attributes!]; next[index] = { ...attribute, approximate: event.target.checked }; update('attributes', next); }} />概数・おおよその表現として扱う</label>
            <button type="button" className="text-button" onClick={() => update('attributes', draft.attributes!.filter((_, position) => position !== index))}>この項目を除く</button>
          </div>)}
        </details>}
        <details className="review-extra">
          <summary>対象項目・値・評価</summary>
          <label>
            対象項目
            <select
              value={draft.item_id}
              onChange={(event) => {
                const next = fields.find(
                  (item) => item.id === event.target.value,
                );
                setDraft((previous) =>
                  previous
                    ? {
                        ...previous,
                        item_id: event.target.value,
                        value:
                          next?.type === "enum"
                            ? (next.options[0] ?? "")
                            : next?.type === "boolean"
                              ? null
                              : next?.type === "number"
                                ? null
                                : String(previous.value ?? ""),
                      }
                    : previous,
                );
              }}
            >
              {!fields.some((item) => item.id === draft.item_id) && (
                <option>{draft.item_id}</option>
              )}
              {fields.map((item) => (
                <option key={item.id} value={item.id}>
                  {item.label}
                </option>
              ))}
            </select>
          </label>
          <label>
            値
            {fields.find((item) => item.id === draft.item_id)?.type ===
            "boolean" ? (
              <select
                value={String(draft.value ?? "")}
                onChange={(event) =>
                  update("value", event.target.value === "" ? null : event.target.value === "true")
                }
              >
                {draft.value === null && <option value="">未確認</option>}
                <option value="true">はい</option>
                <option value="false">いいえ</option>
              </select>
            ) : fields.find((item) => item.id === draft.item_id)?.type ===
              "enum" ? (
              <select
                value={String(draft.value ?? "")}
                onChange={(event) => update("value", event.target.value)}
              >
                {[
                  ...new Set([
                    ...(fields.find((item) => item.id === draft.item_id)
                      ?.options ?? []),
                    String(draft.value ?? ""),
                  ]),
                ].map((value) => (
                  <option key={value} value={value} disabled={!value}>{value || "未確認"}</option>
                ))}
              </select>
            ) : (
              <input
                value={String(draft.value ?? "")}
                onChange={(event) => update("value", event.target.value)}
              />
            )}
          </label>
          <label>
            評価
            <select
              value={draft.sentiment}
              onChange={(event) => update("sentiment", event.target.value)}
            >
              {Object.entries(sentimentLabel).map(([value, label]) => (
                <option key={value} value={value}>
                  {value === "neutral" ? "良し悪しの評価なし" : label}
                </option>
              ))}
            </select>
          </label>
        </details>
      </details>
      {actions}
    </fieldset>
  );
}
