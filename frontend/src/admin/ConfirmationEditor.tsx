import { Plus, Trash2 } from "lucide-react";
import {
  confirmationKindLabel,
  confirmationResolutionLabel,
  type ConfirmationPoint,
  type Message,
} from "../api";

export default function ConfirmationEditor({
  points,
  messages,
  disabled,
  onChange,
}: {
  points: ConfirmationPoint[];
  messages: Message[];
  disabled: boolean;
  onChange: (points: ConfirmationPoint[]) => void;
}) {
  const users = messages.filter((message) => message.role === "user");
  const update = (index: number, change: Partial<ConfirmationPoint>) =>
    onChange(
      points.map((point, current) =>
        current === index ? { ...point, ...change } : point,
      ),
    );
  const newEvidence = () => ({
    message_id: users[0]?.id ?? "",
    quote: users[0]?.text ?? "",
  });
  return (
    <section className="confirmation-editor" aria-label="確認事項の編集">
      <div className="confirmation-editor-heading">
        <button
          type="button"
          className="text-button"
          disabled={disabled || !users.length || points.length >= 20}
          onClick={() =>
            onChange([
              ...points,
              {
                kind: "detail",
                question: "",
                audience: "reviewer",
                resolution: "open",
                evidence: [newEvidence()],
              },
            ])
          }
        >
          <Plus size={16} />
          確認事項を追加
        </button>
      </div>
      {!points.length && (
        <p className="no-confirmation-points">具体的な確認事項はありません。</p>
      )}
      {points.map((point, index) => (
        <div className="confirmation-point" key={index}>
          <div className="confirmation-point-top">
            <strong>確認事項 {index + 1}</strong>
            <button
              type="button"
              className="icon-button"
              disabled={disabled}
              aria-label={`確認事項${index + 1}を削除`}
              onClick={() =>
                onChange(points.filter((_, current) => current !== index))
              }
            >
              <Trash2 size={16} />
            </button>
          </div>
          <label>
            確認内容
            <textarea
              aria-label={`確認事項${index + 1}の内容`}
              rows={2}
              disabled={disabled}
              value={point.question}
              onChange={(event) =>
                update(index, { question: event.target.value })
              }
              placeholder="何を確認し、どう扱うか"
            />
          </label>
          <label>
            確認の状態
            <select
              aria-label={`確認事項${index + 1}の状態`}
              value={point.resolution ?? "open"}
              disabled={disabled}
              onChange={(event) =>
                update(index, {
                  resolution: event.target
                    .value as ConfirmationPoint["resolution"],
                  audience:
                    event.target.value === "open"
                      ? (point.audience ?? "reviewer")
                      : "reviewer",
                })
              }
            >
              {Object.entries(confirmationResolutionLabel).map(
                ([value, label]) => (
                  <option key={value} value={value}>
                    {label}
                  </option>
                ),
              )}
            </select>
          </label>
          <details className="confirmation-evidence">
            <summary>
              関連する発言と確認先 <span>{point.evidence.length} 件</span>
            </summary>
            <div className="two-columns">
              <label>
                確認の種類
                <select
                  aria-label={`確認事項${index + 1}の種類`}
                  value={point.kind}
                  disabled={disabled}
                  onChange={(event) =>
                    update(index, {
                      kind: event.target.value as ConfirmationPoint["kind"],
                    })
                  }
                >
                  {Object.entries(confirmationKindLabel).map(
                    ([value, label]) => (
                      <option key={value} value={value}>
                        {label}
                      </option>
                    ),
                  )}
                </select>
              </label>
              <label>
                判断する人
                <select
                  aria-label={`確認事項${index + 1}の判断対象`}
                  value={point.audience ?? "reviewer"}
                  disabled={disabled || (point.resolution ?? "open") !== "open"}
                  onChange={(event) =>
                    update(index, {
                      audience: event.target
                        .value as ConfirmationPoint["audience"],
                    })
                  }
                >
                  <option value="reviewer">担当者が判断する</option>
                  <option value="visitor">利用者への追加確認が必要</option>
                </select>
              </label>
            </div>
            {point.evidence.map((evidence, evidenceIndex) => (
              <div className="confirmation-evidence-row" key={evidenceIndex}>
                <label>
                  来訪者の発言
                  <select
                    aria-label={`確認事項${index + 1}の根拠${evidenceIndex + 1}の発言`}
                    value={evidence.message_id}
                    disabled={disabled}
                    onChange={(event) => {
                      const message = users.find(
                        (item) => item.id === event.target.value,
                      );
                      update(index, {
                        evidence: point.evidence.map((old, current) =>
                          current === evidenceIndex
                            ? {
                                message_id: event.target.value,
                                quote: message?.text ?? "",
                              }
                            : old,
                        ),
                      });
                    }}
                  >
                    {users.map((message) => (
                      <option value={message.id} key={message.id}>
                        {message.text}
                      </option>
                    ))}
                  </select>
                </label>
                <label>
                  発言の引用
                  <textarea
                    aria-label={`確認事項${index + 1}の根拠${evidenceIndex + 1}の引用`}
                    rows={2}
                    disabled={disabled}
                    value={evidence.quote}
                    onChange={(event) =>
                      update(index, {
                        evidence: point.evidence.map((old, current) =>
                          current === evidenceIndex
                            ? { ...old, quote: event.target.value }
                            : old,
                        ),
                      })
                    }
                  />
                </label>
                {point.evidence.length > 1 && (
                  <button
                    type="button"
                    className="text-button"
                    disabled={disabled}
                    onClick={() =>
                      update(index, {
                        evidence: point.evidence.filter(
                          (_, current) => current !== evidenceIndex,
                        ),
                      })
                    }
                  >
                    この引用を外す
                  </button>
                )}
              </div>
            ))}
            <button
              type="button"
              className="text-button"
              disabled={
                disabled || !users.length || point.evidence.length >= 10
              }
              onClick={() =>
                update(index, { evidence: [...point.evidence, newEvidence()] })
              }
            >
              <Plus size={15} />
              引用を追加
            </button>
            <p>引用には発言どおりの文を入れてください。</p>
          </details>
        </div>
      ))}
      {!!points.length && (
        <p className="confirmation-editor-note">
          回答済み・不明・回答辞退は追加質問の対象にしません。判断を確認メモに残してください。
        </p>
      )}
    </section>
  );
}
