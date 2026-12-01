import { ArrowRight } from 'lucide-react';
import type { ResultTopic } from './ResultsPage';

export function InquiryEvidence({ topic, reviewUrl }: {
  topic: ResultTopic;
  reviewUrl: (id: string, topicId?: string, focusId?: string) => string;
}) {
  const observations = topic.observations?.length ? topic.observations : topic.representative_quotes.map(quote => ({
    id: quote.candidate_id, summary: '', evidence: [quote],
  }));
  return <div className="topic-row-body">
    <p className="results-footnote">施設案内への質問です。設備の不足や案内の不備に関する申告と分けて表示しています。</p>
    {observations.map(item => {
      const focusId = 'review-' + topic.id + '-' + item.id;
      const hasDistinctSummary = item.summary && !item.evidence.some(quote => quote.quote.trim() === item.summary.trim());
      return <article className="inquiry-evidence" key={item.id}>
        {hasDistinctSummary && <h4>{item.summary}</h4>}
        {item.evidence.map((quote, index) => <blockquote key={quote.message_id + index}>{quote.quote}</blockquote>)}
        <a id={focusId} className="text-button" href={reviewUrl(item.id, topic.id, focusId)}>原文・情報の種類を確かめる<ArrowRight size={15}/></a>
      </article>;
    })}
  </div>;
}
