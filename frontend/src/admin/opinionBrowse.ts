import type { VoiceSection } from './ResultsPage';
import type { ThemeObservation } from './SemanticThemes';
import type { OpinionTopic, OpinionVoice } from './opinionTopics';

export type OpinionRating = 'positive' | 'concern';

/** Rate one eligible observation. Its conversation or semantic theme may contain both ratings. */
export function browseSection(voice: ThemeObservation, savedSection?: VoiceSection): VoiceSection {
  const kind = voice.information_type || voice.kind;
  const sentiment = voice.sentiment;
  if (kind === 'inquiry' || savedSection === 'inquiry') return 'inquiry';
  if (kind === 'social') return 'other';

  // An explicit problem or request can be reported in a neutral tone.
  // Conflicting signals or a mixed tone alone do not establish a single rating.
  if (kind === 'appreciation') return sentiment === 'negative' ? 'other' : 'positive';
  if (kind === 'problem' || kind === 'request' || kind === 'improvement_request') {
    return sentiment === 'positive' ? 'other' : 'concern';
  }
  if (sentiment === 'negative') return 'concern';
  if (sentiment === 'positive') return 'positive';
  if (sentiment === 'mixed' || kind) return 'other';
  // Older representative-quote records lack an individual kind. Their saved
  // bucket can identify a request even when the tone was neutral.
  return savedSection || 'other';
}

/** Both the entrance count and its list consume the same scoped, filtered array. */
export function ratingVoices(topics: readonly OpinionTopic[]): Record<OpinionRating, OpinionVoice[]> {
  const ratings: Record<OpinionRating, OpinionVoice[]> = { positive: [], concern: [] };
  const seen = new Set<string>();
  for (const topic of topics) {
    for (const voice of topic.voices) {
      if (seen.has(voice.id)) continue;
      seen.add(voice.id);
      if (voice.section === 'positive' || voice.section === 'concern') ratings[voice.section].push(voice);
    }
  }
  return ratings;
}
