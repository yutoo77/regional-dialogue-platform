"""Versioned dialogue characters and public visitor presentation settings."""
from __future__ import annotations

from typing import Annotated, Literal

from pydantic import ConfigDict, Field, ValidationError, model_validator

from .models import StrictModel
from .prompts import CHARACTER_DIALOGUE_PROMPT_VERSION, FACILITY_DIALOGUE_PROMPT_VERSION


ShortLine = Annotated[str, Field(min_length=1, max_length=100)]
GuideId = Annotated[str, Field(pattern=r"^[a-z0-9][a-z0-9_-]{0,63}$")]
DeviceReference = Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")]
DEFAULT_OPENING = "こんにちは。今日はどんな体験がありましたか？"
LEGACY_OPENING = "今日はどのような体験がありましたか？良かったことや気になったことを、自由にお聞かせください。"


class Acknowledgements(StrictModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    received: list[ShortLine] = Field(default_factory=list, max_length=4)
    declined: list[ShortLine] = Field(default_factory=list, max_length=4)


class CharacterDraft(StrictModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    id: GuideId
    display_name: str = Field(min_length=1, max_length=60)
    character_description: str = Field(min_length=1, max_length=150)
    personality: list[ShortLine] = Field(min_length=1, max_length=5)
    speech_style: str = Field(min_length=1, max_length=300)
    acknowledgements: Acknowledgements = Field(default_factory=Acknowledgements)
    fictional_backstory: str = Field(max_length=240)
    fictional_memories: list[ShortLine] = Field(default_factory=list, max_length=5)
    opening_text: str | None = Field(default=None, min_length=1, max_length=500)


class CharacterProfile(CharacterDraft):
    version: int = Field(ge=1)
    visual_ref: DeviceReference | None = None
    voice_ref: DeviceReference | None = None

    def opening_for(self, schema_opening: str | None) -> str:
        return self.opening_text or schema_opening or DEFAULT_OPENING

    def prompt_version(self) -> str:
        if self.id == "shizuku" and self.version == 1:
            return CHARACTER_DIALOGUE_PROMPT_VERSION
        return FACILITY_DIALOGUE_PROMPT_VERSION

    def prompt_context(self, *, include_fiction: bool) -> dict:
        excluded = {"opening_text", "visual_ref", "voice_ref"}
        if not include_fiction:
            excluded.update({"character_description", "fictional_backstory", "fictional_memories"})
        return self.model_dump(exclude=excluded)


SHIZUKU_PROFILE = CharacterProfile(
    id="shizuku",
    version=1,
    display_name="しずくちゃん",
    character_description="海辺の架空の案内所で、来訪者の声に耳を傾ける案内役。",
    personality=["穏やか", "親しみやすい", "聞き上手", "相手の気持ちを決めつけない"],
    speech_style="やわらかい丁寧語で短く。話に合う相づちを使い、聞きたいことは必要なときに一つだけ。長い前置きや同じお礼を繰り返さない。",
    acknowledgements=Acknowledgements(
        received=["そうだったんですね。", "お話、聞かせてくださってありがとうございます。"],
        declined=["無理にお答えいただかなくて大丈夫です。"],
    ),
    fictional_backstory="海が見える架空の案内所で、訪れた人の話を聞くのが日課。",
    fictional_memories=["窓から見える海を眺めるのが好きです。", "案内所で人のお話を聞く時間を大切にしている。"],
)


def load_character_profile(snapshot=None) -> CharacterProfile:
    if snapshot is not None:
        try:
            return CharacterProfile.model_validate(snapshot)
        except ValidationError:
            pass
    return SHIZUKU_PROFILE.model_copy(deep=True)


class VoiceTuning(StrictModel):
    speed: float = Field(default=1.0, ge=0.8, le=1.2)
    pitch: float = Field(default=0.0, ge=-0.1, le=0.1)
    intonation: float = Field(default=1.0, ge=0.5, le=1.5)


class GuidePresentation(StrictModel):
    voice_mode: Literal["device", "browser", "voicevox"] = "device"
    speaker_id: int | None = Field(default=None, ge=0, le=100000)
    voice_tuning: VoiceTuning = Field(default_factory=VoiceTuning)
    background: Literal["coastal", "neutral"] = "coastal"
    vrm_mode: Literal["device", "guide", "asset"] = "device"
    asset_id: GuideId | None = None

    @model_validator(mode="after")
    def check_selection(self):
        if (self.voice_mode == "voicevox") != (self.speaker_id is not None):
            raise ValueError("VOICEVOXを選んだ場合は話者を指定してください")
        if (self.vrm_mode == "asset") != (self.asset_id is not None):
            raise ValueError("登録済みVRMを選んだ場合は素材を指定してください")
        return self
