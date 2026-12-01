import { useEffect, useRef, useState, type FormEvent } from "react";
import { ArrowRight, Check, LoaderCircle, Plus, Trash2 } from "lucide-react";
import { api, type Field, type Schema, type Survey } from "../api";
import { useUnsavedChanges } from "../navigation";
import { sampleSurvey, type Common } from "../ui";
import { StaffToolButton } from "./StaffToolButton";
import VisitorPublication from "./VisitorPublication";
import { useStaffAccess } from "./StaffAccess";
import "./visitor-publication.css";
import "./survey-workspace.css";

const fieldTypeLabel: Record<Field["type"], string> = {
  string: "テキスト",
  number: "数値",
  boolean: "はい・いいえ",
  enum: "選択肢",
};

const blankSurvey = { title: "", purpose: "", collection_targets: "", reference_material: "" };

export default function SurveyPage({
  surveys,
  selectedSurvey,
  setSurveyId,
  busy,
  generationEnabled,
  usesAI,
  run,
  refresh,
  notice,
}: Common & {
  surveys: Survey[];
  selectedSurvey?: Survey;
  setSurveyId: (id: string) => void;
  generationEnabled: boolean;
  usesAI: boolean;
  notice: (s: string) => void;
}) {
  const { account, canManage, staffOnly } = useStaffAccess();
  const [creating, setCreating] = useState(false),
    [form, setForm] = useState(blankSurvey),
    [editing, setEditing] = useState<Schema | null>(null),
    [categoryText, setCategoryText] = useState("");
  const newest = selectedSurvey?.schemas?.at(-1);
  const detailHeading = useRef<HTMLHeadingElement>(null);
  const focusDetail = useRef(false);
  const dirtyDraft = newest && editing?.status === "draft" && editing.id === newest.id && (
    categoryText !== newest.categories.join("、") ||
    JSON.stringify(editing.fields) !== JSON.stringify(newest.fields)
  );
  const dirty = creating ? Object.values(form).some(value => value.trim()) : !!dirtyDraft;
  const confirmDiscard = useUnsavedChanges(dirty || busy,
    busy ? "収集設定を処理中です。いま移動しますか？" : "収集設定に未保存の入力があります。破棄して移動しますか？");
  const proposalNotice = usesAI && generationEnabled && editing?.status !== "draft"
    ? "設定案の作成時に、調査名・目的・収集内容・参考資料をAIの接続先に送ります。" : undefined;

  function resetDraft() {
    setEditing(newest ? structuredClone(newest) : null);
    setCategoryText(newest?.categories.join("、") ?? "");
  }

  useEffect(() => {
    if (!focusDetail.current || !detailHeading.current) return;
    detailHeading.current.focus();
    focusDetail.current = false;
  }, [creating, selectedSurvey?.id]);
  useEffect(() => {
    if (selectedSurvey) {
      setCreating(false);
      setForm(blankSurvey);
    }
  }, [selectedSurvey?.id]);
  useEffect(() => {
    // A refresh after proposing must not overwrite edits made to that same draft.
    if (editing?.id === newest?.id && editing?.status === newest?.status) return;
    resetDraft();
  }, [newest?.id, newest?.status]);
  const create = (e: FormEvent) => {
    e.preventDefault();
    void run(async () => {
      const s = await api<Survey>("/surveys", "POST", form);
      setSurveyId(s.id);
      await refresh();
      setCreating(false);
      setForm(blankSurvey);
      notice("調査を作成しました。");
    });
  };
  const propose = () =>
    run(async () => {
      const s = await api<Schema>(
        `/surveys/${selectedSurvey!.id}/schema/propose`,
        "POST",
      );
      setEditing(s);
      setCategoryText(s.categories.join("、"));
      await refresh();
      notice("設定案を作成しました。");
    });
  const save = async () => {
    if (!editing) return;
    const s = await api<Schema>(`/schemas/${editing.id}`, "PUT", {
      ...(editing.opening_prompt ? { opening_prompt: editing.opening_prompt } : {}),
      ...(editing.follow_up_policy ? { follow_up_policy: editing.follow_up_policy } : {}),
      fields: editing.fields.map((f) => ({
        ...f,
        options: f.options.map((v) => v.trim()).filter(Boolean),
      })),
      categories: categoryText
        .split(/[、,\n]/)
        .map((s) => s.trim())
        .filter(Boolean),
    });
    setEditing(s);
    setCategoryText(s.categories.join("、"));
    return s;
  };
  const updateField = (i: number, key: keyof Field, value: unknown) =>
    setEditing((s) =>
      s
        ? {
            ...s,
            fields: s.fields.map((f, j) =>
              j === i ? { ...f, [key]: value } : f,
            ),
          }
        : null,
    );
  return (
    <div className="staff-survey-workspace">
      <section className="survey-workspace-index" aria-labelledby="survey-workspace-list">
        <header className="survey-workspace-heading">
          <h2 id="survey-workspace-list">調査一覧</h2>
          <StaffToolButton
            label="新しい調査"
            icon={Plus}
            tooltipSide="bottom"
            data-active={creating || undefined}
            disabled={busy}
            onClick={() => {
              if (creating) detailHeading.current?.focus();
              else if (confirmDiscard()) {
                resetDraft();
                setForm(blankSurvey);
                focusDetail.current = true;
                setCreating(true);
              }
            }}
          />
        </header>
        <ul className="survey-workspace-list">
          {surveys.map(s => {
            const current = !creating && selectedSurvey?.id === s.id;
            return <li key={s.id}>
              <button
                type="button"
                aria-current={current ? "true" : undefined}
                className="survey-card"
                disabled={busy}
                onClick={() => {
                  if (current) detailHeading.current?.focus();
                  else if (confirmDiscard()) {
                    setForm(blankSurvey);
                    focusDetail.current = true;
                    setSurveyId(s.id);
                    setCreating(false);
                  }
                }}
              >
                <strong>{s.title}</strong>
                {!s.active_schema_id && <span>準備中</span>}
              </button>
            </li>;
          })}
        </ul>
      </section>
      <div>
        {creating ? (
          <section className="survey-workspace-create">
            <h2 ref={detailHeading} tabIndex={-1}>新しい調査を作成</h2>
            <form onSubmit={create}>
              <label>
                調査名
                <input
                  required
                  maxLength={160}
                  value={form.title}
                  onChange={(e) => setForm({ ...form, title: e.target.value })}
                  placeholder="例：展望エリアの来訪者ヒアリング"
                />
              </label>
              <label>
                調査目的
                <textarea
                  required
                  rows={3}
                  value={form.purpose}
                  onChange={(e) =>
                    setForm({ ...form, purpose: e.target.value })
                  }
                  placeholder="何を知り、どのような改善につなげたいですか？"
                />
              </label>
              <details className="survey-workspace-disclosure">
                <summary>収集内容・参考資料（任意）</summary>
                <label>
                  収集したい内容
                  <textarea
                    rows={3}
                    value={form.collection_targets}
                    onChange={(e) =>
                      setForm({ ...form, collection_targets: e.target.value })
                    }
                    placeholder="体験の良かった点、困った点、対象の場所、改善要望など"
                  />
                </label>
                <label>
                  既存の質問票・分類表など
                  <textarea
                    rows={3}
                    value={form.reference_material}
                    onChange={(e) =>
                      setForm({ ...form, reference_material: e.target.value })
                    }
                    placeholder="参照する質問や分類、確認ルールを貼り付けてください。"
                  />
                </label>
                <button
                  type="button"
                  className="text-button"
                  onClick={() => setForm(sampleSurvey)}
                >
                  観光調査の例を入力
                </button>
              </details>
              <div className="form-actions">
                <button className="button" disabled={busy}>
                  {busy ? (
                    <LoaderCircle className="spin" size={16} />
                  ) : null}
                  調査を保存
                </button>
              </div>
            </form>
          </section>
        ) : selectedSurvey ? (
          <>
            <section className="survey-workspace-detail">
              <h2 ref={detailHeading} tabIndex={-1}>{selectedSurvey.title}</h2>
              <p>{selectedSurvey.purpose}</p>
              {(selectedSurvey.collection_targets || selectedSurvey.reference_material) && (
                <details key={selectedSurvey.id} className="survey-workspace-disclosure">
                  <summary>調査の詳細</summary>
                  <dl className="survey-workspace-facts">
                    {selectedSurvey.collection_targets && <div><dt>収集内容</dt><dd>{selectedSurvey.collection_targets}</dd></div>}
                    {selectedSurvey.reference_material && <div><dt>参考資料・分類表</dt><dd className="pre-wrap">{selectedSurvey.reference_material}</dd></div>}
                  </dl>
                </details>
              )}
              {selectedSurvey.active_schema_id && (!staffOnly || account && canManage) &&
                <details key={`invitation:${selectedSurvey.id}`} className="survey-workspace-disclosure"
                  open={window.location.hash === "#visitor-publication" || undefined}>
                  <summary>来訪者への案内</summary>
                  {!staffOnly && <div className="survey-visitor-invitation">
                    <label>来訪者用URL<input aria-label="来訪者用URL" readOnly value={`${window.location.origin}/visit/${selectedSurvey.id}`} onFocus={event => event.target.select()} /></label>
                    <a className="button secondary" href={`/visit/${selectedSurvey.id}`}>来訪者画面を開く<ArrowRight size={16} /></a>
                  </div>}
                  <VisitorPublication surveyId={selectedSurvey.id} />
                </details>
              }
            </section>
            <section className="survey-workspace-schema">
              <div className="survey-workspace-heading">
                <h2>収集設定{editing && <span className="survey-workspace-version">第{editing.version}版</span>}</h2>
                {editing?.status === "draft" && <span className="survey-workspace-note">下書き</span>}
                {editing && editing.status !== "draft" && generationEnabled && <button className="text-button" type="button"
                  aria-describedby={proposalNotice ? "survey-proposal-notice" : undefined}
                  disabled={busy} onClick={() => void propose()}>新しい版の案を作る</button>}
              </div>
              {proposalNotice && <p className="survey-workspace-note" id="survey-proposal-notice">{proposalNotice}</p>}
              {!generationEnabled && <p className="survey-workspace-note" role="status">設定案の作成は現在停止しています。</p>}
              {editing ? (
                <>
                  {editing.status === "draft" ? <fieldset disabled={busy}>
                    <label>
                      分類候補
                      <span className="optional">読点またはカンマで区切る</span>
                      <input
                        value={categoryText}
                        onChange={(e) => setCategoryText(e.target.value)}
                      />
                    </label>
                    {editing.fields.map((f, i) => (
                      <div className="field-editor" key={i}>
                        <div className="field-editor-heading">
                          <span>収集項目 {i + 1}</span>
                          <button
                            type="button"
                            className="icon-button"
                            aria-label={`収集項目${i + 1}を削除`}
                            onClick={() =>
                              setEditing({
                                ...editing,
                                fields: editing.fields.filter(
                                  (_, j) => i !== j,
                                ),
                              })
                            }
                          >
                            <Trash2 size={15} />
                          </button>
                        </div>
                        <div className="two-columns">
                          <label>
                            項目ID
                            <input
                              value={f.id}
                              onChange={(e) =>
                                updateField(i, "id", e.target.value)
                              }
                            />
                          </label>
                          <label>
                            項目名
                            <input
                              value={f.label}
                              onChange={(e) =>
                                updateField(i, "label", e.target.value)
                              }
                            />
                          </label>
                        </div>
                        <div className="two-columns">
                          <label>
                            値の型
                            <select
                              value={f.type}
                              onChange={(e) =>
                                updateField(i, "type", e.target.value)
                              }
                            >
                              <option value="string">テキスト</option>
                              <option value="number">数値</option>
                              <option value="boolean">はい・いいえ</option>
                              <option value="enum">選択肢</option>
                            </select>
                          </label>
                          <label>
                            確認条件
                            <input
                              value={f.confirmation_rule}
                              onChange={(e) =>
                                updateField(
                                  i,
                                  "confirmation_rule",
                                  e.target.value,
                                )
                              }
                            />
                          </label>
                        </div>
                        {f.type === "enum" && (
                          <label>
                            選択肢
                            <input
                              value={f.options.join("、")}
                              onChange={(e) =>
                                updateField(
                                  i,
                                  "options",
                                  e.target.value
                                    .split(/[、,]/)
                                    .map((v) => v.trim()),
                                )
                              }
                            />
                          </label>
                        )}
                        <label className="checkbox-label">
                          <input
                            type="checkbox"
                            checked={f.required}
                            onChange={(e) =>
                              updateField(i, "required", e.target.checked)
                            }
                          />
                          必須項目として確認する
                        </label>
                      </div>
                    ))}
                    <button
                        className="text-button"
                        type="button"
                        onClick={() =>
                          setEditing({
                            ...editing,
                            fields: [
                              ...editing.fields,
                              {
                                id: "item_" + (editing.fields.length + 1),
                                label: "新しい項目",
                                type: "string",
                                options: [],
                                required: false,
                                confirmation_rule: "",
                              },
                            ],
                          })
                        }
                      >
                        <Plus size={15} />
                        項目を追加
                    </button>
                  </fieldset> : <>
                    <dl className="survey-workspace-facts">
                      <div><dt>分類</dt><dd>{editing.categories.join("、") || "未設定"}</dd></div>
                      <div><dt>収集する項目</dt><dd>{editing.fields.map(field => field.label).join("、") || "未設定"}</dd></div>
                    </dl>
                    <details key={editing.id} className="survey-workspace-disclosure">
                      <summary>項目の詳細</summary>
                      <dl className="survey-workspace-facts">
                        {editing.fields.map((field, index) => <div key={index}>
                          <dt>{field.label}</dt>
                          <dd>
                            <p>{fieldTypeLabel[field.type]}{field.required && " · 必須"}</p>
                            {field.type === "enum" && field.options.length > 0 && <p>{field.options.join("、")}</p>}
                            {field.confirmation_rule && <p>{field.confirmation_rule}</p>}
                            <details><summary>項目ID</summary><code>{field.id}</code></details>
                          </dd>
                        </div>)}
                      </dl>
                      <p className="survey-workspace-note">新しい版を確定しても、過去の会話は元の版に紐付きます。</p>
                    </details>
                  </>}
                  {editing.status === "draft" && (
                    <div className="form-actions">
                        <button
                          className="button secondary"
                          disabled={busy}
                          onClick={() =>
                            void run(async () => {
                              await save();
                              await refresh();
                              notice("下書きを保存しました。");
                            })
                          }
                        >
                          下書きを保存
                        </button>
                        <button
                          className="button"
                          disabled={busy}
                          onClick={() =>
                            void run(async () => {
                              const s = await save();
                              if (!s) return;
                              await api(`/schemas/${s.id}/confirm`, "POST");
                              await refresh();
                              notice("収集設定を確定しました。");
                            })
                          }
                        >
                          <Check size={16} />
                          収集設定を確定
                        </button>
                    </div>
                  )}
                </>
              ) : (
                <div className="survey-workspace-empty">
                  <p>調査目的に沿った分類と項目の案を作れます。</p>
                  {generationEnabled &&
                  <button
                    className="button"
                    disabled={busy}
                    aria-describedby={proposalNotice ? "survey-proposal-notice" : undefined}
                    onClick={() => void propose()}
                  >
                    {busy && <LoaderCircle className="spin" size={16} />}
                    設定案を作る
                  </button>}
                </div>
              )}
            </section>
          </>
        ) : (
          <p className="survey-workspace-note">{surveys.length ? "調査を選んでください。" : "まだ調査がありません。"}</p>
        )}
      </div>
    </div>
  );
}
