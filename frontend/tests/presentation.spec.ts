import { test, expect } from '@playwright/test';
import { avatarActivity, avatarPose, presentationPose, safePresentation } from '../src/avatar/presentation';
import { mouthFrame } from '../src/avatar/playback';

test('限定した応答姿勢だけを受け入れ、実再生時計の停止・再開・終了へ従う', () => {
  const plan={expression:'gentle',gesture:'nod',intensity:.3};
  const frame={mode:'vowels' as const,time:.5,elapsed:.5};
  expect(presentationPose(plan,frame,true,false).pitch).toBeGreaterThan(0);
  expect(presentationPose(plan,frame,true,false)).toEqual(presentationPose(plan,frame,true,false));
  expect(presentationPose(plan,{...frame,mode:'none'},false,false)).toMatchObject({expression:'neutral',weight:0,pitch:0});
  expect(presentationPose(plan,{mode:'vowels',time:.1,elapsed:3.1},true,false).pitch).toBe(0); // second sentence must not repeat first cue
  expect(presentationPose(plan,frame,true,true).pitch).toBe(0);
  expect(presentationPose(plan,{mode:'simple',time:0},true,false)).toMatchObject({timed:false,pitch:0});
  expect(presentationPose(plan,undefined,false,false).weight).toBe(0);
  expect(safePresentation({expression:'angry',gesture:'script',intensity:1})).toMatchObject({expression:'neutral',gesture:'none',intensity:0});
  expect(safePresentation({expression:'warm',gesture:'nod',intensity:NaN}).intensity).toBe(0);
});

test('聞き取り姿勢と一度だけの視線・お辞儀を使い、待機や中断では首を振り続けない', () => {
  expect(avatarActivity('starting')).toBe(avatarActivity('listening'));
  expect(avatarActivity('preparing_speech')).toBe(avatarActivity('thinking'));
  const idle = avatarPose('idle', undefined, undefined, 1, 1, false);
  expect(avatarPose('idle', undefined, undefined, 10, 10, false).yaw).toBe(idle.yaw);
  expect(avatarPose('listening', undefined, undefined, 1, .5, false).lean).toBeGreaterThan(idle.lean);
  expect(avatarPose('thinking', undefined, undefined, 1, .8, false).gazeX).toBeGreaterThan(0);
  expect(avatarPose('thinking', undefined, undefined, 4, 3.8, false).gazeX).toBe(0);
  expect(avatarPose('completed', undefined, undefined, 4, .6, false).pitch).toBeGreaterThan(.06);
  expect(avatarPose('completed', undefined, undefined, 7, 3.6, false).pitch).toBe(0);
  expect(avatarPose('completed', undefined, undefined, 4, .6, true)).toMatchObject({ pitch: 0, blink: 0, breath: 0 });
  const paused = avatarPose('paused_speech', { expression: 'warm', gesture: 'nod', intensity: .3 }, { mode: 'vowels', time: .5 }, 4, .5, false);
  expect(paused).toMatchObject({ pitch: 0, expressionWeight: 0, breath: 0 });
});

test('口形は再生frameに従い、無効時は閉口し、低減設定でも実母音は保つ', () => {
  expect(mouthFrame(undefined, true, 1).weight).toBe(0);
  expect(mouthFrame({ mode: 'vowels', time: NaN, vowel: 'i', weight: .7 }, true, 1).weight).toBe(0);
  const frame = { mode: 'vowels' as const, time: .8, vowel: 'i' as const, weight: .7 };
  expect(mouthFrame(frame, true, 1, true)).toEqual({ vowel: 'i', weight: .7, timed: true });
  expect(mouthFrame(frame, false, 1).weight).toBe(0);
  expect(mouthFrame({ mode: 'simple', time: 0 }, true, 1, true).weight).toBe(mouthFrame({ mode: 'simple', time: 0 }, true, 2, true).weight);
});

test('案内役の挨拶は一度だけ頭と肩を動かし、動きを減らす設定でも表情を保つ', () => {
  const peak = avatarPose('greeting', undefined, undefined, .75, .75, false);
  expect(peak).toMatchObject({ expression: 'warm', pitch: .055, arms: .045 });
  expect(avatarPose('greeting', undefined, undefined, 4, 4, false)).toMatchObject({ pitch: 0, arms: 0 });
  expect(avatarPose('greeting', undefined, undefined, .75, .75, true)).toMatchObject({
    expression: 'warm', pitch: 0, arms: 0, blink: 0,
  });
});
