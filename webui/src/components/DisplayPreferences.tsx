import {
  setWorkspacePreferences,
  useWorkspacePreferences,
} from "../workspacePreferences";
export function DisplayPreferences() {
  const p = useWorkspacePreferences();
  return (
    <article className="panel preferences-panel">
      <div className="panel-heading">
        <div>
          <span className="eyebrow">工作区偏好</span>
          <h2>按自己的习惯观察</h2>
        </div>
        <span className="status-chip">自动保存在本机浏览器</span>
      </div>
      <div className="preferences-grid">
        <label>
          涨跌配色
          <select
            value={p.colors}
            onChange={(e) =>
              setWorkspacePreferences({
                colors: e.target.value as "cn" | "global",
              })
            }
          >
            <option value="cn">红涨绿跌 · A 股</option>
            <option value="global">绿涨红跌 · 国际</option>
          </select>
        </label>
        <label>
          研究布局
          <select
            value={p.layout}
            onChange={(e) =>
              setWorkspacePreferences({
                layout: e.target.value as "monitor" | "focus",
              })
            }
          >
            <option value="monitor">图表 + 行动证据</option>
            <option value="focus">专注图表</option>
          </select>
        </label>
        <label>
          像素办公室
          <select
            value={p.office}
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
        </label>
        <label>
          办公室动画
          <select
            value={p.motion ? "on" : "off"}
            onChange={(e) =>
              setWorkspacePreferences({ motion: e.target.value === "on" })
            }
          >
            <option value="on">允许 · 遵循系统减少动画</option>
            <option value="off">静态画面</option>
          </select>
        </label>
      </div>
    </article>
  );
}
