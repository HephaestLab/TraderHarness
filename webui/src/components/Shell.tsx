import {
  Activity,
  Bot,
  ChartNoAxesCombined,
  Cog,
  Database,
  FlaskConical,
  GitCompareArrows,
  LayoutDashboard,
  PanelLeftClose,
  PanelLeftOpen,
  Radio,
  Sparkles,
  WalletCards,
  ShieldCheck,
  CalendarDays,
  Menu,
  X,
} from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { Link, NavLink, Outlet, useLocation } from "react-router-dom";
import { useCodexPage } from "../codex/PageBridge";
import {
  setWorkspacePreferences,
  useWorkspacePreferences,
} from "../workspacePreferences";
import { ExecutorNotifications } from "./Execution";

// Each item describes a user task. Group labels only separate lists visually;
// they are never routes or selected parents of another feature.
const navigation = [
  {
    to: "/",
    label: "工作台",
    icon: LayoutDashboard,
    group: "work",
    mobile: true,
  },
  { to: "/agents", label: "策略库", icon: Bot, group: "work", mobile: false },
  { to: "/live", label: "回测运行", icon: Radio, group: "work", mobile: true },
  {
    to: "/paper/accounts",
    label: "模拟盘",
    icon: WalletCards,
    group: "work",
    mobile: true,
  },
  {
    to: "/results",
    label: "回测结果",
    icon: ChartNoAxesCombined,
    group: "work",
    mobile: true,
  },
  {
    to: "/compare",
    label: "策略对比",
    icon: GitCompareArrows,
    group: "research",
    mobile: false,
  },
  {
    to: "/experiments",
    label: "优化实验",
    icon: FlaskConical,
    group: "research",
    mobile: false,
  },
  {
    to: "/data",
    label: "数据管理",
    icon: Database,
    group: "research",
    mobile: false,
  },
  {
    to: "/showcase",
    label: "遮罩对照",
    icon: ShieldCheck,
    group: "tools",
    mobile: false,
  },
  {
    to: "/paper/daily",
    label: "单日模拟",
    icon: CalendarDays,
    group: "tools",
    mobile: false,
  },
];

export function Shell() {
  const { siteToolsAvailable } = useCodexPage();
  const { pathname, search } = useLocation();
  const params = new URLSearchParams(search);
  const recordKey =
    params.get("file") ?? params.get("run") ?? params.get("account") ?? "";
  const preferences = useWorkspacePreferences();
  const canonicalPath =
    pathname === "/paper"
      ? "/paper/daily"
      : pathname === "/backtests/new" ||
          (pathname === "/" &&
            (params.has("agent") || params.get("new") === "1"))
        ? "/live"
        : pathname;
  const active = navigation.find((item) => item.to === canonicalPath);
  const [more, setMore] = useState(false);
  const dialog = useRef<HTMLDialogElement>(null);
  const menuButton = useRef<HTMLButtonElement>(null);
  const restoreMenuFocus = useRef(false);
  useEffect(() => {
    window.scrollTo(0, 0);
  }, [pathname, recordKey]);
  useEffect(() => {
    document.documentElement.dataset.marketColors = preferences.colors;
  }, [preferences.colors]);
  useEffect(() => {
    if (more) {
      if (dialog.current?.showModal) dialog.current.showModal();
      else dialog.current?.setAttribute("open", "");
    } else if (restoreMenuFocus.current) {
      menuButton.current?.focus();
      restoreMenuFocus.current = false;
    }
  }, [more]);
  const closeMenu = () => {
    restoreMenuFocus.current = true;
    setMore(false);
  };

  const itemLink = (item: (typeof navigation)[number], inMenu = false) => {
    const Icon = item.icon;
    const selected = item.to === canonicalPath;
    return (
      <Link
        key={item.to}
        to={item.to}
        title={item.label}
        aria-current={selected ? "page" : undefined}
        className={`nav-link${selected ? " active" : ""}${!item.mobile ? " desktop-destination" : ""}`}
        onClick={inMenu ? closeMenu : undefined}
        data-codex-kind="custom"
        data-codex-id={`navigation-${inMenu ? "menu-" : ""}${item.to === "/" ? "dashboard" : item.to.slice(1)}`}
        data-codex-label={`导航到${item.label}`}
        data-codex-identifiers={JSON.stringify({
          view: item.to === "/" ? "dashboard" : item.to.slice(1),
          route: item.to,
        })}
      >
        <Icon size={18} />
        <span>{item.label}</span>
      </Link>
    );
  };

  return (
    <div
      className={`app-shell workspace-shell attention-shell${preferences.collapsed ? " nav-collapsed" : ""}`}
    >
      <a className="skip-link" href="#main-content">
        跳到主要内容
      </a>
      <aside className="sidebar">
        <Link className="brand" to="/" aria-label="TraderHarness 工作台">
          <span className="brand-mark">TH</span>
          <span className="brand-copy">
            <strong>TraderHarness</strong>
            <small>策略研究工作台</small>
          </span>
        </Link>
        <nav className="nav" aria-label="主导航">
          {navigation.map((item, index) => (
            <div
              key={item.to}
              className={`nav-entry${item.mobile ? " mobile-destination" : ""}${index && item.group !== navigation[index - 1].group ? " nav-divider" : ""}`}
            >
              {itemLink(item)}
            </div>
          ))}
          <button
            ref={menuButton}
            className={`nav-link mobile-more${active && !active.mobile ? " active" : ""}`}
            aria-label="更多功能"
            aria-haspopup="dialog"
            aria-expanded={more}
            onClick={() => setMore(true)}
          >
            <Menu size={18} />
            <span>更多</span>
          </button>
        </nav>
        <div className="sidebar-footer">
          <NavLink className="nav-settings" to="/settings" title="设置">
            <Cog size={18} />
            <span>设置</span>
          </NavLink>
          <div className="system-state">
            <Activity size={14} />
            <span>本地研究 · 模拟资金</span>
          </div>
          <button
            className="nav-collapse"
            aria-label={preferences.collapsed ? "展开导航" : "收起导航"}
            onClick={() =>
              setWorkspacePreferences({ collapsed: !preferences.collapsed })
            }
          >
            {preferences.collapsed ? (
              <PanelLeftOpen size={17} />
            ) : (
              <>
                <PanelLeftClose size={17} />
                <span>收起导航</span>
              </>
            )}
          </button>
        </div>
      </aside>
      <div className="main-column">
        <header className="topbar">
          <span className="breadcrumb">
            {active?.label ?? "设置"}
            <span> / A 股研究</span>
          </span>
          <div className="topbar-meta">
            <span
              className={`codex-context-status${siteToolsAvailable ? " connected" : ""}`}
              title="可在 Codex 中标注当前页面"
            >
              <Sparkles size={13} />
              {siteToolsAvailable ? "Codex 已连接" : "支持 Codex 标注"}
            </span>
            <ExecutorNotifications />
            <Link className="mobile-settings" to="/settings" aria-label="设置">
              <Cog size={18} />
            </Link>
          </div>
        </header>
        <main id="main-content" tabIndex={-1} className="content">
          <Outlet />
        </main>
      </div>
      {more && (
        <dialog
          ref={dialog}
          className="destination-dialog"
          aria-label="全部功能"
          onCancel={(event) => {
            event.preventDefault();
            closeMenu();
          }}
          onClose={closeMenu}
          onClick={(event) => {
            if (event.target === event.currentTarget) closeMenu();
          }}
        >
          <div className="destination-dialog-body">
            <header>
              <h2>全部功能</h2>
              <button
                className="icon-button"
                aria-label="关闭全部功能"
                onClick={closeMenu}
                autoFocus
              >
                <X size={20} />
              </button>
            </header>
            <nav aria-label="全部功能导航">
              {navigation.map((item) => itemLink(item, true))}
              <Link className="nav-link" to="/settings" onClick={closeMenu}>
                <Cog size={18} />
                <span>设置</span>
              </Link>
            </nav>
          </div>
        </dialog>
      )}
    </div>
  );
}
