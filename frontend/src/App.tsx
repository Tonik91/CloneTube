import { useCallback, useEffect, useRef, useState } from "react";
import type { FormEvent } from "react";
import { errorMessage, getChannel, getMe, hasStatus, logout } from "./api";
import type { User } from "./api";
import { AdminRoles } from "./AdminRoles";
import { AuthForm } from "./AuthForm";
import { ChannelPage } from "./ChannelPage";
import { Icon } from "./Icon";
import { Avatar } from "./MediaDetails";
import { Link, Navigation, authUrl, channelUrl, channelUsername, playlistRoute, safeReturnPath, searchUrl, useNavigation, watchId } from "./navigation";
import { Moderation, reportStatus } from "./Moderation";
import { PlaylistLibrary } from "./PlaylistLibrary";
import { PlaylistPage } from "./PlaylistPage";
import { Studio } from "./Studio";
import { SubscriptionFeed, SubscriptionSidebar, Subscriptions, useSubscribedChannels } from "./Subscriptions";
import { SubscriptionChanged } from "./subscriptionState";
import { Catalog, EmptyState, Watch } from "./VideoPages";
import { preferencesStore, usePreferences } from "./preferences";
import { SettingsPage } from "./SettingsPage";

type Account = User | "checking" | null;
const SESSION_CHECK_TIMEOUT_MS = 5000;

const navItems = [
  { href: "/", label: "Главная", icon: "home" },
  { href: "/subscriptions", label: "Подписки", icon: "subscriptions" },
  { href: "/playlists", label: "Плейлисты", icon: "playlist" },
  { href: "/studio", label: "Мои видео", icon: "videos" },
] as const;

const moderationNav = { href: "/moderation", label: "Модерация", icon: "shield" } as const;
const rolesNav = { href: "/admin/roles", label: "Пользователи и роли", icon: "user" } as const;

function useDesktopLayout() {
  const [desktop, setDesktop] = useState(() => typeof window === "undefined" ||
    window.matchMedia("(min-width: 1024px)").matches);
  useEffect(() => {
    const query = window.matchMedia("(min-width: 1024px)");
    const update = () => setDesktop(query.matches);
    query.addEventListener("change", update);
    return () => query.removeEventListener("change", update);
  }, []);
  return desktop;
}

export function App() {
  const { location, navigate } = useNavigation();
  const [account, setAccount] = useState<Account>("checking");
  const [identifier, setIdentifier] = useState("");
  const [notice, setNotice] = useState("");
  const [logoutBusy, setLogoutBusy] = useState(false);
  const [collapsed, setCollapsed] = useState(false);
  const [drawerOpen, setDrawerOpen] = useState(false);
  const [subscriptionRevision, setSubscriptionRevision] = useState(0);
  const [staffCheck, setStaffCheck] = useState<{ path: string; error?: string }>();
  const desktop = useDesktopLayout();
  const toggle = useRef<HTMLButtonElement>(null);
  const menu = useRef<HTMLDetailsElement>(null);
  const main = useRef<HTMLElement>(null);
  const previousPath = useRef(location);
  const accountRequest = useRef<AbortController>(null);
  const user = account === "checking" ? null : account;
  const { preferences, ready } = usePreferences();
  const changeAccount = useCallback((authenticated: User | null) => {
    void preferencesStore.setAccount(authenticated?.id ?? null);
    setAccount(authenticated);
  }, []);
  const accountName = user?.username;
  const [profileAvatar, setProfileAvatar] = useState<{ username: string; source: string | null }>();
  const avatarRevision = useRef(0);

  useEffect(() => {
    if (!accountName) return;
    const controller = new AbortController();
    const revision = avatarRevision.current;
    void getChannel(accountName, controller.signal).then((channel) => {
      if (!controller.signal.aborted && revision === avatarRevision.current) {
        setProfileAvatar({ username: accountName, source: channel.avatar_url });
      }
    }).catch(() => {});
    return () => controller.abort();
  }, [accountName]);

  function updateProfileAvatar(username: string, url: string | null) {
    const revision = ++avatarRevision.current;
    setProfileAvatar({ username, source: url && `${url}?v=${Date.now()}-${revision}` });
  }
  const url = new URL(location, "https://clonetube.invalid");
  const pathname = url.pathname.replace(/\/$/, "") || "/";
  const query = pathname === "/search" ? url.searchParams.get("q") ?? "" : "";
  const next = safeReturnPath(url.searchParams.get("next"));
  const uploadOpen = pathname === "/studio" && url.searchParams.get("upload") === "1";
  const sharedTab = pathname === "/shared-videos";
  const studioPage = pathname === "/studio" || sharedTab;
  const ownPlaylists = pathname === "/playlists";
  const staffPage = pathname === moderationNav.href || pathname === rolesNav.href ? pathname : null;
  const privatePage = studioPage || ownPlaylists || staffPage !== null;
  const canModerate = user?.role === "MODERATOR" || user?.role === "ADMIN";
  const isAdmin = user?.role === "ADMIN";
  const visibleNav = [...navItems, ...(canModerate ? [moderationNav] : []), ...(isAdmin ? [rolesNav] : [])];
  const reportFilter = reportStatus(url.searchParams.get("status"));
  const videoId = watchId(pathname);
  const playlist = playlistRoute(url, !!videoId);
  const username = channelUsername(pathname);
  const channelPlaylists = url.searchParams.get("tab") === "playlists";
  const authMode = pathname === "/login" ? "login" : pathname === "/register" ? "register" : undefined;
  const [searchInput, setSearchInput] = useState(query);

  const refreshAccount = useCallback(() => {
    accountRequest.current?.abort();
    const controller = new AbortController();
    accountRequest.current = controller;
    const signal = AbortSignal.any([controller.signal, AbortSignal.timeout(SESSION_CHECK_TIMEOUT_MS)]);
    void getMe(signal).then((authenticated) => {
      if (controller.signal.aborted) return;
      changeAccount(authenticated);
      if (staffPage) setStaffCheck({ path: staffPage });
    }).catch((error: unknown) => {
      if (controller.signal.aborted) return;
      if (hasStatus(error, 401)) {
        changeAccount(null);
      }
      else if (staffPage) setStaffCheck({ path: staffPage, error: errorMessage(error) });
      else {
        setAccount((current) => current === "checking" ? null : current);
        setNotice(errorMessage(error));
      }
    }).finally(() => {
      if (accountRequest.current === controller) accountRequest.current = null;
    });
  }, [staffPage, changeAccount]);

  useEffect(() => {
    setStaffCheck(undefined);
    refreshAccount();
    function onReturn() { if (document.visibilityState === "visible") refreshAccount(); }
    window.addEventListener("focus", onReturn);
    document.addEventListener("visibilitychange", onReturn);
    return () => {
      accountRequest.current?.abort();
      window.removeEventListener("focus", onReturn);
      document.removeEventListener("visibilitychange", onReturn);
    };
  }, [refreshAccount]);

  useEffect(() => {
    if (!user || !staffPage) return;
    const timer = window.setInterval(() => {
      if (document.visibilityState === "visible" && !accountRequest.current) refreshAccount();
    }, 15_000);
    return () => window.clearInterval(timer);
  }, [user?.id, staffPage, refreshAccount]);

  useEffect(() => {
    setSearchInput(query);
  }, [query, pathname]);

  useEffect(() => {
    if (previousPath.current === location) return;
    setDrawerOpen(false);
    if (menu.current) menu.current.open = false;
    const oldPath = previousPath.current.split("?")[0];
    previousPath.current = location;
    if (!authMode && oldPath !== pathname) main.current?.focus({ preventScroll: true });
  }, [location, pathname, authMode]);

  useEffect(() => {
    if (account === null && privatePage) {
      navigate(authUrl("login", uploadOpen ? "/studio?upload=1" : staffPage ? safeReturnPath(location) : pathname), { replace: true });
    } else if (user && authMode) {
      navigate(next, { replace: true });
    }
  }, [account, user, pathname, privatePage, staffPage, location, uploadOpen, authMode, next, navigate]);

  useEffect(() => {
    if (desktop) setDrawerOpen(false);
  }, [desktop]);

  useEffect(() => {
    function closeMenus(event: KeyboardEvent) {
      if (event.key !== "Escape") return;
      const element = menu.current;
      if (element?.open) {
        element.open = false;
        element.querySelector("summary")?.focus();
        return;
      }
      if (drawerOpen) {
        setDrawerOpen(false);
        toggle.current?.focus();
      }
    }
    function closeOutside(event: PointerEvent) {
      const element = menu.current;
      if (element?.open && !element.contains(event.target as Node)) element.open = false;
    }
    document.addEventListener("keydown", closeMenus);
    document.addEventListener("pointerdown", closeOutside);
    return () => {
      document.removeEventListener("keydown", closeMenus);
      document.removeEventListener("pointerdown", closeOutside);
    };
  }, [drawerOpen]);

  function afterRegister(username: string, loginProblem: string) {
    setIdentifier(username);
    setNotice(loginProblem);
    navigate(authUrl("login", next), { replace: true });
  }

  function afterLogin(authenticated: User) {
    accountRequest.current?.abort();
    changeAccount(authenticated);
    setIdentifier("");
    setNotice("");
    navigate(next, { replace: true });
  }

  function openUpload() {
    const destination = "/studio?upload=1";
    navigate(user ? destination : authUrl("login", destination));
  }

  const closeUpload = useCallback(() => navigate("/studio", { replace: true }), [navigate]);
  const expireSession = useCallback(() => {
    accountRequest.current?.abort();
    changeAccount(null);
    setNotice("Сессия завершена. Войдите снова.");
    setIdentifier("");
  }, [changeAccount]);
  const sidebarExpanded = desktop ? !collapsed : drawerOpen;
  const subscriptionPage = useSubscribedChannels(user?.id, subscriptionRevision,
    sidebarExpanded || pathname === "/subscriptions", expireSession);
  const refreshSubscriptions = useCallback(() => setSubscriptionRevision((current) => current + 1), []);

  async function signOut() {
    if (logoutBusy) return;
    setLogoutBusy(true);
    setNotice("");
    try {
      await logout();
      accountRequest.current?.abort();
      changeAccount(null);
      if (privatePage) navigate("/", { replace: true });
      if (menu.current) menu.current.open = false;
    } catch (error) {
      if (hasStatus(error, 401)) expireSession();
      else setNotice(errorMessage(error));
    } finally {
      setLogoutBusy(false);
    }
  }

  function search(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    navigate(searchUrl(searchInput));
  }

  return (
    <Navigation.Provider value={navigate}>
    <SubscriptionChanged.Provider value={refreshSubscriptions}>
      <div className={`app-shell${collapsed ? " sidebar-compact" : ""}`} data-card-density={preferences.density}>
        <a className="skip-to-content" href="#content">К основному содержанию</a>
        <header className="site-header">
          <div className="header-brand">
            <button ref={toggle} type="button" className="icon-button menu-toggle" aria-label="Навигация"
              aria-expanded={desktop ? !collapsed : drawerOpen} aria-controls="site-navigation"
              onClick={() => desktop ? setCollapsed(!collapsed) : setDrawerOpen(!drawerOpen)}>
              <Icon name="menu" />
            </button>
            <Link className="brand" href="/">
              <span className="brand-mark" aria-hidden="true"><Icon name="brand" /></span>CloneTube
            </Link>
          </div>

          <form className="search-bar" role="search" onSubmit={search}>
            <input aria-label="Поиск видео" type="search" placeholder="Введите название видео"
              maxLength={240} value={searchInput} onChange={(event) => setSearchInput(event.currentTarget.value)} />
            <button type="submit" aria-label="Найти"><Icon name="search" /></button>
          </form>

          <div className="header-actions">
            <button className="button button-subtle header-upload" type="button" onClick={openUpload}
              disabled={account === "checking"} aria-label="Загрузить видео">
              <Icon name="upload" /><span>Загрузить</span>
            </button>
            {!user && <Link className="button sign-in" href={authUrl("login", safeReturnPath(location))}
              aria-label="Войти"><Icon name="user" /><span>Войти</span></Link>}
            <Link className="icon-button header-settings" href="/settings" aria-label="Настройки" title="Настройки"
              aria-current={pathname === "/settings" ? "page" : undefined}><Icon name="settings" /></Link>
            {user && <details className="profile-menu" name="header-popover" ref={menu}>
              <summary className="icon-button" aria-label={`Профиль @${user.username}`}>
                <Avatar name={user.username} source={profileAvatar?.username === user.username ? profileAvatar.source : null} />
              </summary>
              <div className="profile-popover">
                <Link className="profile-channel" href={channelUrl(user.username)}>
                  Мой канал <strong>@{user.username}</strong>
                </Link>
                <button className="button button-subtle" type="button" onClick={signOut} disabled={logoutBusy}>
                  {logoutBusy ? "Выходим…" : "Выйти"}
                </button>
              </div>
            </details>}
          </div>
        </header>

        <div className="layout">
          {drawerOpen && <button className="menu-backdrop" aria-label="Закрыть меню" type="button"
            onClick={() => { setDrawerOpen(false); toggle.current?.focus(); }} />}
          <aside className={`sidebar${drawerOpen ? " sidebar-open" : ""}`}>
            <nav id="site-navigation" aria-label="Основная навигация">
              {visibleNav.map(({ href, label, icon }) => href === "/subscriptions"
                ? <SubscriptionSidebar key={href} page={user ? subscriptionPage : undefined} pathname={pathname}
                  expanded={sidebarExpanded} onNavigate={() => setDrawerOpen(false)} />
                : <Link key={href} href={href} className="nav-item" title={label}
                  aria-current={pathname === href || (href === "/studio" && sharedTab) ||
                    (href === "/playlists" && !!playlist && !videoId) ? "page" : undefined} onClick={() => setDrawerOpen(false)}>
                  <Icon name={icon} /><span>{label}</span>
                </Link>)}
            </nav>
          </aside>

          <main className="content" id="content" ref={main} tabIndex={-1}>
            {notice && <p className="feedback error" role="alert">{notice}</p>}
            {pathname === "/" && <>
              <div className="page-heading"><h1>Главная</h1></div>
              {user && <SubscriptionFeed key={user.id} revision={subscriptionRevision} onSessionExpired={expireSession} />}
              <Catalog key="feed" />
            </>}
            {pathname === "/search" && <>
              <div className="page-heading"><h1>Результаты поиска</h1></div>
              <Catalog key={`search:${query}`} mode="search" query={query} />
            </>}
            {videoId && (account === "checking" || !ready
              ? <p className="feedback" role="status">Открываем видео…</p>
              : <Watch id={videoId} playlist={playlist} user={user} onSessionExpired={expireSession} />)}
            {pathname === "/settings" && (account === "checking"
              ? <p className="feedback" role="status">Открываем настройки…</p>
              : <SettingsPage key={user?.id ?? "guest"} user={user} sessionBusy={logoutBusy}
                onSessionChanged={refreshAccount} />)}
            {username && <ChannelPage key={`${username}:${user?.id ?? "guest"}`} username={username}
              playlists={channelPlaylists} openEditor={url.searchParams.get("edit") === "1"} user={user} onAvatarChanged={updateProfileAvatar} onSessionExpired={expireSession} />}
            {playlist && !videoId && <PlaylistPage key={`${playlist.id}:${user?.id ?? "guest"}`}
              route={playlist} user={user} onSessionExpired={expireSession} />}
            {ownPlaylists && user && <PlaylistLibrary key={user.id} user={user} onSessionExpired={expireSession} />}
            {pathname === "/subscriptions" && (account === "checking"
              ? <p className="feedback" role="status">Проверяем вход…</p>
              : <Subscriptions user={user} page={subscriptionPage} />)}
            {studioPage && user && <nav className="studio-tabs" aria-label="Разделы моих видео">
              <Link href="/studio" aria-current={!sharedTab ? "page" : undefined}>Мои публикации</Link>
              <Link href="/shared-videos" aria-current={sharedTab ? "page" : undefined}>Доступные мне</Link>
            </nav>}
            {sharedTab && user && <>
              <div className="page-heading"><h1>Доступные мне</h1></div>
              <Catalog key={user.id} mode="shared" onSessionExpired={expireSession} />
            </>}
            {(authMode || privatePage && !staffPage) && account === "checking" &&
              <p className="feedback" role="status">Проверяем вход…</p>}
            {pathname === "/studio" && user && <Studio key={user.id} username={user.username} uploadOpen={uploadOpen}
              onUpload={openUpload} onCloseUpload={closeUpload} onSessionExpired={expireSession} />}
            {authMode && account === null && <AuthForm key={authMode} mode={authMode}
              identifier={identifier} next={next} onRegister={afterRegister} onLogin={afterLogin} />}
            {staffPage && account !== null && (staffCheck?.path !== staffPage
              ? <p className="feedback" role="status">Проверяем полномочия…</p>
              : staffCheck.error
                ? <EmptyState title="Не удалось проверить полномочия">
                  <p role="alert">{staffCheck.error}</p>
                  <button type="button" className="button button-subtle" onClick={refreshAccount}>Повторить</button>
                </EmptyState>
                : user && (staffPage === moderationNav.href && canModerate
                  ? <Moderation key={`${user.id}:${user.role}`} status={reportFilter}
                    onFilter={(status) => navigate(status === "OPEN" ? moderationNav.href : `${moderationNav.href}?status=${status}`)}
                    onSessionExpired={expireSession} onAccessDenied={refreshAccount} />
                  : staffPage === rolesNav.href && isAdmin
                    ? <AdminRoles key={user.id} account={user} onSessionExpired={expireSession}
                      onAccessDenied={refreshAccount} onRoleChanged={refreshAccount} />
                    : <EmptyState title="Недостаточно полномочий">
                      <Link className="button button-subtle" href="/">На главную</Link>
                    </EmptyState>))}
            {!videoId && !playlist && !username && !authMode && !privatePage && !["/", "/search", "/subscriptions", "/settings"].includes(pathname) &&
              <EmptyState title={pathname.startsWith("/watch/") ? "Видео недоступно" : "Страница не найдена"}>
                <Link className="button button-subtle" href="/">На главную</Link>
              </EmptyState>}
          </main>
        </div>
      </div>
    </SubscriptionChanged.Provider>
    </Navigation.Provider>
  );
}
