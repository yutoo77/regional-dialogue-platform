import { Accessibility, Armchair, HelpCircle, Info, Landmark, MessageCircle, Mountain, Route, Sparkles, Volume2 } from 'lucide-react';

export const topicIcons = {
  default: { name: '標準', icon: MessageCircle },
  scenery: { name: '景色', icon: Mountain },
  cleaning: { name: '清掃', icon: Sparkles },
  wayfinding: { name: '順路', icon: Route },
  reception: { name: '受付', icon: Info },
  rest: { name: '休憩', icon: Armchair },
  noise: { name: '音', icon: Volume2 },
  exhibition: { name: '展示', icon: Landmark },
  access: { name: 'アクセシビリティ', icon: Accessibility },
  question: { name: '質問', icon: HelpCircle },
};

export type TopicIcon = keyof typeof topicIcons;
export type CategoryDisplay = {
  id: string;
  category: string;
  display_name: string | null;
  icon: TopicIcon;
  icon_source?: 'ai' | 'demo' | 'manual' | 'default';
  suggested_icon?: TopicIcon | null;
};
export interface SchemaDisplay {
  schema_id: string;
  schema_version: number;
  active: boolean;
  revision: number;
  updated_at: string | null;
  categories: CategoryDisplay[];
}
export type SurveyDisplay = { survey_id: string; schemas: SchemaDisplay[] };
export const topicDisplayPath = '/staff/topic-display';
export const topicDisplayFor = (surveyId: string) => topicDisplayPath + '?' + new URLSearchParams({ survey_id: surveyId });
