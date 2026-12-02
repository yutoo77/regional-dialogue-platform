export const states: Record<string, string> = { ok: '完了', held: '保留', fallback: '代替経路', error: '失敗', skipped: '対象外',
  queued: '待機中', running: '処理中', succeeded: '完了', failed: '失敗', recent: '応答あり', stale: '応答なし',
  unknown: '未確認', attention: '要確認', observed: '記録あり', unobserved: '記録なし' };
export const names: Record<string, string> = { 'turn.reply': '来訪者への返答', 'turn.request': '来訪者との対話', 'provider.call': 'モデル実行',
  'provider.denied': '送信前に停止', 'rag.search': '資料検索', 'rag.assess': '根拠判定', 'guidance.verify': '案内と出典の確認',
  'worker.job': '会話後の整理',
  'turn.route': '対話経路の選択', 'turn.receive': '発言の保存', 'turn.save': '返答の保存',
  'conversation.close': '会話終了', 'embedding.query': '検索文のEmbedding', 'guidance': '施設案内', 'guidance.generate': '案内生成',
  'extract.generate': '意見抽出', 'extract.verify': '原文・引用の検査', 'summary.generate': '要約生成', 'summary.verify': '要約の検査',
  'rag.alias_catalog': '資料の呼び名を照合', 'rag.answer_options': '回答候補の選定',
  'semantic.judge': '関連話題の判定', 'semantic.commit': '話題の関連付け', 'summary.queue': '要約の受付',
  'schema.setup': '収集設定', 'schema.propose': '収集項目の提案' };
export const tasks: Record<string, string> = { extract: '意見抽出', extraction: '意見抽出', summary: '要約', schema: '収集設定', dialogue: '対話',
  guidance: '施設案内', topics: '話題の整理', knowledge_assess: '根拠判定', semantic_group: '関連話題の判定' };
export const reasons: Record<string, string> = { no_evidence: '案内の根拠なし', no_candidates: '検索候補なし',
  no_searchable_documents: '使える案内資料なし', source_expired: '資料の期限切れ', source_changed: '資料が更新された',
  summary_source_changed: '要約の根拠が更新された',
  question_unclear: '追加確認が必要', source_conflict: '資料の記載が不一致', budget_denied: '利用上限',
  timeout: '時間切れ', rate_limit: '接続の混雑', connection_failed: '接続に失敗', connection_timed_out: '接続が時間切れ',
  provider_error: 'モデルのエラー', worker_failure: '会話後の整理に失敗', search_failed: '検索に失敗',
  output_validation: '出力の形式を確認できなかった' };
export const number = new Intl.NumberFormat('ja-JP', { maximumFractionDigits: 1 });
export const usdNumber = new Intl.NumberFormat('en-US', { maximumFractionDigits: 6 });
export const usd = (value?: number | null) => value == null ? '不明' : `${usdNumber.format(value)} USD`;
export const stamp = (value: number) => new Date(value * 1000).toLocaleString('ja-JP', { month: 'numeric', day: 'numeric', hour: '2-digit', minute: '2-digit' });
export const duration = (value?: number | null) => value == null ? '未計測' : value >= 1000 ? `${number.format(value / 1000)}秒` : `${number.format(value)} ms`;
export const counts = (values: Record<string, number>, labels = states) => Object.entries(values).map(([key, count]) => `${labels[key] ?? key} ${number.format(count)}件`).join(' · ');
