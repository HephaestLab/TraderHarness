import { useEffect, useRef, useState } from "react";
import type { RunContext } from "../liveDerived";
import type { LiveEvent } from "../types";
import {
  setWorkspacePreferences,
  useWorkspacePreferences,
} from "../workspacePreferences";
import { eventTypeLabel } from "../locale";
import "./OfficeFloor.css";
import { projectEvidence } from "../activityProjection";

interface Clip {
  frames: [number, number, number, number][];
  anchor: [number, number];
  fps: number;
  holds: number[];
}
interface Manifest {
  room: string;
  characters: string;
  rig: { sceneScale: number; seat: [number, number] };
  clips: Record<string, Clip>;
  props: Record<string, { src: string; anchor: [number, number] }>;
  support: {
    base: string;
    front: string;
    seat: [number, number];
    typingTarget: [number, number];
    typingSource: [number, number];
  };
}
export function OfficeFloor({
  agents,
  latestEvent,
  events,
  runContext,
  className,
  activity,
  onAgentClick,
}: {
  agents: Array<{ id: string; name: string }>;
  latestEvent?: LiveEvent;
  events?: LiveEvent[];
  runContext?: RunContext;
  className?: string;
  activity?: string;
  onAgentClick?: (id: string) => void;
}) {
  const preferences = useWorkspacePreferences();
  const canvas = useRef<HTMLCanvasElement>(null);
  const [assets, setAssets] = useState<{
    manifest: Manifest;
    images: Record<string, HTMLImageElement>;
  }>();
  const [error, setError] = useState("");
  const [visible, setVisible] = useState(true);
  const [pageVisible, setPageVisible] = useState(!document.hidden);
  const [reduced, setReduced] = useState(
    () =>
      window.matchMedia?.("(prefers-reduced-motion: reduce)").matches ?? false,
  );
  const [agentId, setAgentId] = useState("");
  const currentAgent = agents.find((a) => a.id === agentId) ?? agents[0];
  const latest = [...(events ?? []), ...(latestEvent ? [latestEvent] : [])]
    .filter((e) => !e.data.agent_id || e.data.agent_id === currentAgent?.id)
    .sort((a, b) => b.sequence - a.sequence)[0];
  const label =
    activity ||
    (runContext?.status === "done"
      ? "运行已完成"
      : runContext?.status === "failed"
        ? "运行已中断"
        : latest?.type === "tool_call"
          ? projectEvidence(
              String(latest.sequence),
              latest as unknown as Record<string, unknown>,
            ).title
          : latest
            ? eventTypeLabel(latest.type)
            : agents.length
              ? "等待已确认动作"
              : "尚无运行中的策略");
  const working =
    /正在|执行中/.test(label) && !/等待|中断|暂停|失败/.test(label);
  useEffect(() => {
    if (preferences.office === "off" || assets) return;
    let closed = false;
    void (async () => {
      try {
        const response = await fetch("/assets/studio-v2/manifest.json");
        if (!response.ok) throw Error("素材清单暂不可用");
        const manifest: Manifest = await response.json();
        const sources = {
          room: manifest.room,
          characters: manifest.characters,
          chairBase: manifest.support.base,
          chairFront: manifest.support.front,
          ...Object.fromEntries(
            Object.entries(manifest.props).map(([id, p]) => [id, p.src]),
          ),
        };
        const entries = await Promise.all(
          Object.entries(sources).map(async ([id, src]) => {
            const image = new Image();
            image.src = `/assets/studio-v2/${src}`;
            await image.decode();
            return [id, image] as const;
          }),
        );
        if (!closed)
          setAssets({ manifest, images: Object.fromEntries(entries) });
      } catch (e) {
        if (!closed) setError(`办公室素材加载失败：${String(e)}`);
      }
    })();
    return () => {
      closed = true;
    };
  }, [preferences.office, assets]);
  useEffect(() => {
    const query = window.matchMedia?.("(prefers-reduced-motion: reduce)");
    const onMotion = () => setReduced(query?.matches ?? false);
    const onPage = () => setPageVisible(!document.hidden);
    query?.addEventListener("change", onMotion);
    document.addEventListener("visibilitychange", onPage);
    return () => {
      query?.removeEventListener("change", onMotion);
      document.removeEventListener("visibilitychange", onPage);
    };
  }, []);
  useEffect(() => {
    if (!canvas.current || !window.IntersectionObserver) return;
    const observer = new IntersectionObserver(([entry]) =>
      setVisible(entry.isIntersecting),
    );
    observer.observe(canvas.current);
    return () => observer.disconnect();
  }, [preferences.office]);
  useEffect(() => {
    if (!assets) return;
    const g = canvas.current?.getContext("2d");
    if (!g) return;
    const { manifest: m, images } = assets;
    let raf = 0;
    let lastPaint = 0;
    const start = performance.now();
    const draw = (t: number) => {
      g.imageSmoothingEnabled = false;
      g.clearRect(0, 0, 960, 640);
      g.drawImage(images.room, 0, 0);
      const prop = (id: string, x: number, y: number) =>
        g.drawImage(
          images[id],
          x - m.props[id].anchor[0],
          y - m.props[id].anchor[1],
        );
      prop("rug", 173, 574);
      prop("archive", 211, 375);
      prop("plant", 97, 418);
      prop("console", 800, 378);
      prop("lounge", 176, 548);
      prop("desk", 477, 499);
      const action = working ? "typing-north" : "idle-south";
      const clip = m.clips[action];
      let cursor =
        (((t - start) / 1000) * clip.fps) %
        clip.holds.reduce((a, b) => a + b, 0);
      let frame = 0;
      for (let i = 0; i < clip.holds.length; i++) {
        if (cursor < clip.holds[i]) {
          frame = i;
          break;
        }
        cursor -= clip.holds[i];
      }
      const r = clip.frames[frame];
      const scale = m.rig.sceneScale;
      if (currentAgent?.id) {
        let x = 678,
          y = 553;
        if (working) {
          x = m.support.typingTarget[0];
          y =
            m.support.typingTarget[1] +
            (144 - m.support.typingSource[1]) * scale;
          const seatY = y + (m.rig.seat[1] - 144) * scale;
          g.drawImage(
            images.chairBase,
            Math.round(x - m.support.seat[0]),
            Math.round(seatY - m.support.seat[1]),
          );
        } else prop("chair", 477, 530);
        g.drawImage(
          images.characters,
          ...r,
          Math.round(x - clip.anchor[0] * scale),
          Math.round(y - clip.anchor[1] * scale),
          r[2] * scale,
          r[3] * scale,
        );
        if (working) {
          const seatY = y + (m.rig.seat[1] - 144) * scale;
          g.drawImage(
            images.chairFront,
            Math.round(x - m.support.seat[0]),
            Math.round(seatY - m.support.seat[1]),
          );
        }
      } else prop("chair", 477, 530);
      if (canvas.current) {
        canvas.current.dataset.action = working ? "typing" : "idle";
        canvas.current.dataset.frame = String(frame);
      }
    };
    draw(start);
    const enabled =
      preferences.motion &&
      !reduced &&
      visible &&
      pageVisible &&
      preferences.office !== "off";
    const tick = (t: number) => {
      if (t - lastPaint >= 1000 / 30) {
        draw(t);
        lastPaint = t;
      }
      raf = requestAnimationFrame(tick);
    };
    if (enabled) raf = requestAnimationFrame(tick);
    return () => cancelAnimationFrame(raf);
  }, [
    assets,
    working,
    currentAgent?.id,
    preferences.motion,
    preferences.office,
    reduced,
    visible,
    pageVisible,
  ]);
  return (
    <section
      className={`code-office ${preferences.office} ${className ?? ""}`}
      aria-label="智能体实时运行大厅"
    >
      <header>
        <div>
          <span className="eyebrow">策略研究室</span>
          <strong>{currentAgent?.name || "等待策略"}</strong>
        </div>
        <div className="office-controls">
          <select
            aria-label="办公室显示方式"
            value={preferences.office}
            onChange={(e) =>
              setWorkspacePreferences({
                office: e.target.value as "small" | "full" | "off",
              })
            }
          >
            <option value="small">小窗</option>
            <option value="full">展开</option>
            <option value="off">关闭</option>
          </select>
          {preferences.office !== "off" && (
            <button
              className="button compact"
              disabled={reduced}
              aria-pressed={!preferences.motion || reduced}
              onClick={() =>
                setWorkspacePreferences({ motion: !preferences.motion })
              }
            >
              {preferences.motion && !reduced
                ? "暂停办公室动画"
                : "播放办公室动画"}
            </button>
          )}
        </div>
      </header>
      {preferences.office !== "off" && (
        <>
          <div className="code-office-scene">
            {error ? (
              <p role="alert">{error}</p>
            ) : (
              <canvas
                ref={canvas}
                width={960}
                height={640}
                role="img"
                aria-label={`${currentAgent?.name || "空研究室"}：${label}`}
              />
            )}
            <button
              className="office-agent-link"
              disabled={!currentAgent || !onAgentClick}
              onClick={() => currentAgent && onAgentClick?.(currentAgent.id)}
            >
              {label}
              {onAgentClick ? " · 查看依据 →" : ""}
            </button>
          </div>
          <footer>
            {agents.length > 1 ? (
              <label>
                独立策略账户{" "}
                <select
                  aria-label="办公室策略"
                  value={currentAgent?.id}
                  onChange={(e) => setAgentId(e.target.value)}
                >
                  {agents.map((a) => (
                    <option key={a.id} value={a.id}>
                      {a.name}
                    </option>
                  ))}
                </select>
              </label>
            ) : (
              <span>{agents.length ? "1 个策略执行者" : "尚未连接执行者"}</span>
            )}
            <span>
              动作说明以账户记录为准 ·{" "}
              {reduced ? "跟随系统减少动画" : "代码绘制 V2"}
            </span>
          </footer>
        </>
      )}
    </section>
  );
}
