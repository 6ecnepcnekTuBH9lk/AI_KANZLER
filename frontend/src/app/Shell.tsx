import { useEffect, useState, type ReactNode } from "react";
import { Drawer, Tooltip } from "antd";
import {
  AppstoreOutlined,
  DatabaseOutlined,
  FolderOpenOutlined,
  HistoryOutlined,
  InboxOutlined,
  LinkOutlined,
  MenuFoldOutlined,
  MenuUnfoldOutlined,
  SettingOutlined,
  ShopOutlined,
  ShoppingOutlined,
  SkinOutlined,
} from "@ant-design/icons";
import {
  moduleEntryHref,
  entryModules,
  ozonAdministrationRoute,
  yandexMarketAdministrationRoute,
  lamodaAdministrationRoute,
  masterDataRoute,
  masterDataTitle,
  matchingRoute,
  matchingTitle,
  stockKpiRoute,
  wbAdministrationRoute,
  type ModuleId,
} from "../config/modules";
import brand from "../assets/kanzler-symbol.png";

const mobileQuery = "(max-width: 767px)";

export function Shell({
  path,
  lastJobs,
  children,
}: {
  path: string;
  lastJobs: Partial<Record<ModuleId, string>>;
  children: ReactNode;
}) {
  const [mobile, setMobile] = useState(
    () => window.matchMedia(mobileQuery).matches,
  );
  const [collapsed, setCollapsed] = useState(
    () => window.localStorage.getItem("kanzler-sidebar") === "collapsed",
  );
  const [openForPath, setOpenForPath] = useState<string | null>(null);
  useEffect(() => {
    const query = window.matchMedia(mobileQuery);
    const update = () => setMobile(query.matches);
    query.addEventListener("change", update);
    return () => query.removeEventListener("change", update);
  }, []);
  const drawerOpen = mobile && openForPath === path;
  const compact = !mobile && collapsed;
  const navLink = (
    route: string,
    title: string,
    icon: ReactNode,
    href = `#${route}`,
  ) => (
    <Tooltip title={compact ? title : undefined} placement="right">
      <a
        className="nav-link"
        href={href}
        aria-label={route === masterDataRoute || route === matchingRoute ? title : undefined}
        aria-current={
          path === route ||
          (route === stockKpiRoute && path.startsWith(route + "/"))
            ? "page"
            : undefined
        }
        onClick={() => setOpenForPath(null)}
      >
        <span aria-hidden="true">{icon}</span>
        {!compact && (route === masterDataRoute || route === matchingRoute) ? (
          <span className="nav-title-lines">{title.replace(" ", "\n")}</span>
        ) : (
          <span className={compact ? "sr-only" : ""}>{title}</span>
        )}
      </a>
    </Tooltip>
  );
  const navigation = (
    <nav
      id="platform-navigation"
      aria-label="Основная навигация"
      className="navigation"
    >
      {navLink("/", "Главная", <AppstoreOutlined />)}
      {[...new Set(entryModules.map((m) => m.department))].map((department) => (
        <div className="nav-group" key={department}>
          <div className={compact ? "sr-only" : "nav-group-label"}>
            {department}
          </div>
          {entryModules
            .filter((m) => m.department === department)
            .map((m) => (
              <div key={m.id}>
                {navLink(
                  m.id === "delivery_gmroi" ? stockKpiRoute : m.route,
                  m.title,
                  <m.icon />,
                  moduleEntryHref(m, lastJobs[m.id]),
                )}
              </div>
            ))}
        </div>
      ))}
      <div className="nav-group">
        <div className={compact ? "sr-only" : "nav-group-label"}>Администрирование</div>
        {navLink("/projects", "Каталог проектов", <FolderOpenOutlined />)}
        {navLink("/history", "История операций", <HistoryOutlined />)}
        {navLink("/settings", "Настройки", <SettingOutlined />)}
        <hr className="nav-admin-divider" />
        {navLink(wbAdministrationRoute, "API WB", <ShoppingOutlined />)}
        {navLink(ozonAdministrationRoute, "API Ozon", <InboxOutlined />)}
        {navLink(yandexMarketAdministrationRoute, "API Яндекс Маркет", <ShopOutlined />)}
        {navLink(lamodaAdministrationRoute, "API Lamoda", <SkinOutlined />)}
        {navLink(masterDataRoute, masterDataTitle, <DatabaseOutlined />)}
        {navLink(matchingRoute, matchingTitle, <LinkOutlined />)}
      </div>
    </nav>
  );
  const toggleLabel = mobile
    ? "Открыть меню"
    : collapsed
      ? "Развернуть меню"
      : "Свернуть меню";
  return (
    <>
      <a
        className="skip-link"
        href="#main-content"
        onClick={(e) => {
          e.preventDefault();
          document.getElementById("main-content")?.focus();
        }}
      >
        К содержимому
      </a>
      <header className="topbar">
        <Tooltip title={toggleLabel}>
          <button
            type="button"
            className="nav-toggle"
            aria-label={toggleLabel}
            aria-expanded={mobile ? drawerOpen : !collapsed}
            aria-controls={
              mobile && !drawerOpen ? undefined : "platform-navigation"
            }
            onClick={() => {
              if (mobile) setOpenForPath(drawerOpen ? null : path);
              else {
                window.localStorage.setItem(
                  "kanzler-sidebar",
                  collapsed ? "expanded" : "collapsed",
                );
                setCollapsed(!collapsed);
              }
            }}
          >
            {collapsed || mobile ? (
              <MenuUnfoldOutlined />
            ) : (
              <MenuFoldOutlined />
            )}
          </button>
        </Tooltip>
        <a className="brand" href="#/" onClick={() => setOpenForPath(null)}>
          <img src={brand} width={30} height={30} alt="" />
          <span>KANZLER AI</span>
        </a>
      </header>
      <div className={`app-shell${compact ? " is-compact" : ""}`}>
        {!mobile && <aside className="sidebar">{navigation}</aside>}
        <main
          id="main-content"
          tabIndex={-1}
          className={
            path.startsWith("/modules/") ? "content module-stack" : "content"
          }
        >
          {children}
        </main>
      </div>
      {mobile && (
        <Drawer
          title="Навигация"
          placement="left"
          size={280}
          open={drawerOpen}
          onClose={() => setOpenForPath(null)}
          destroyOnHidden
          className="navigation-drawer"
        >
          {navigation}
        </Drawer>
      )}
    </>
  );
}
