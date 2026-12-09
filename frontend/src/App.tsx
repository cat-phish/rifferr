import {
  ActionIcon,
  AppShell,
  Badge,
  Burger,
  Button,
  Group,
  Menu,
  NavLink,
  Select,
  Text,
  Title,
} from "@mantine/core";
import { lazy, Suspense, useState, useSyncExternalStore } from "react";
import { Link, Route, Routes, useLocation, useNavigate } from "react-router";
import { auth } from "./api/auth";
import { signOut } from "./api/session";
import { UndoDecisionButton } from "./components/UndoAlbum";
import { useProfile, withProfile } from "./hooks/useProfile";
import { useAppEvents, useReviewQueue, useWorkflowSteps } from "./hooks/useReviewQueue";
import { OTHER_WORKFLOW, reviewWorkflows, workflowLink } from "./lib/review";
import { DashboardPage } from "./pages/DashboardPage";
import { LibraryPage } from "./pages/LibraryPage";
import { ReviewPage } from "./pages/ReviewPage";
import { RunPage } from "./pages/RunPage";
import { RunsPage } from "./pages/RunsPage";
import { ScriptsPage } from "./pages/ScriptsPage";
import { SignedOut } from "./pages/SignedOut";
import { WorkflowHubPage } from "./pages/WorkflowHubPage";
import { WorkflowsPage } from "./pages/WorkflowsPage";

const WorkflowEditPage = lazy(() =>
  import("./pages/WorkflowEditPage").then((m) => ({ default: m.WorkflowEditPage })),
);
const SettingsPage = lazy(() =>
  import("./pages/SettingsPage").then((m) => ({ default: m.SettingsPage })),
);
const RulesPage = lazy(() => import("./pages/RulesPage").then((m) => ({ default: m.RulesPage })));
const ScriptPage = lazy(() =>
  import("./pages/ScriptPage").then((m) => ({ default: m.ScriptPage })),
);

/** Routes (F-UI-SHELL Interfaces). `/` is the queue dashboard (F-DASHBOARD DASHBOARD-14);
 * `/runs` stays the runs list. `/workflows` is the hub with each workflow's page and its
 * review items; `/review` links go on there; `/workflow-files` is the list to trust, start
 * and edit workflows (UI-REFRESH-23). */
export function App() {
  const signedOut = useSyncExternalStore(auth.subscribe, auth.isSignedOut);
  if (signedOut) return <SignedOut />;
  return (
    <Shell>
      <Suspense fallback={<Text c="dimmed">Loading…</Text>}>
        <Routes>
          <Route path="/" element={<DashboardPage />} />
          <Route path="/runs" element={<RunsPage />} />
          <Route path="/runs/:id" element={<RunPage />} />
          <Route path="/workflows" element={<ReviewPage hub />} />
          <Route path="/workflows/:name" element={<WorkflowHubPage />} />
          <Route path="/workflow-files" element={<WorkflowsPage />} />
          <Route path="/workflow-files/:name/edit" element={<WorkflowEditPage />} />
          <Route path="/scripts" element={<ScriptsPage />} />
          <Route path="/rules" element={<RulesPage />} />
          <Route path="/scripts/:name" element={<ScriptPage />} />
          <Route path="/library" element={<LibraryPage />} />
          <Route path="/review" element={<ReviewPage />} />
          <Route path="/settings" element={<SettingsPage />} />
        </Routes>
      </Suspense>
    </Shell>
  );
}

/** Sign out of this browser, or end every session (SECURITY-16). */
function AccountMenu() {
  const leave = (everywhere: boolean) => {
    void signOut(everywhere).then(() => {
      auth.markSignedOut();
    });
  };
  return (
    <Menu position="bottom-end">
      <Menu.Target>
        <Button variant="subtle" size="compact-sm" data-testid="account-menu">
          Account
        </Button>
      </Menu.Target>
      <Menu.Dropdown>
        <Menu.Item
          onClick={() => {
            leave(false);
          }}
        >
          Sign out
        </Menu.Item>
        <Menu.Item
          color="red"
          onClick={() => {
            leave(true);
          }}
        >
          Sign out everywhere
        </Menu.Item>
      </Menu.Dropdown>
    </Menu>
  );
}

/** Profile switcher, navigation and the page area (UI-SHELL-2). */
function Shell({ children }: { children: React.ReactNode }) {
  const { profile, profiles, setProfile } = useProfile();
  const { pathname } = useLocation();
  const navigate = useNavigate();
  const queue = useReviewQueue(profile);
  useAppEvents();
  const waiting = queue.data?.length ?? 0;
  // Every workflow under Workflows, always listed, with its count (UI-REFRESH-22, -23).
  const workflows = reviewWorkflows(useWorkflowSteps(profile).data ?? [], queue.data ?? [], true);
  const match = /^\/workflows\/([^/]+)/.exec(pathname);
  const open = match?.[1] === undefined ? null : decodeURIComponent(match[1]);
  const openWorkflow = open === OTHER_WORKFLOW ? "" : open;
  const [reviewOpen, setReviewOpen] = useStoredFlag("rifferr.nav.review-open", true);
  // On a phone the navigation sits behind a menu button and closes after each move
  // (UI-SHELL-14).
  const [menuAt, setMenuAt] = useState<string | null>(null);
  const menuOpen = menuAt === pathname;
  const nav: { label: string; to: string; active: boolean; count?: number }[] = [
    { label: "Dashboard", to: "/", active: pathname === "/" },
    { label: "Runs", to: "/runs", active: pathname.startsWith("/runs") },
    {
      label: "Workflows",
      to: "/workflows",
      active: pathname.startsWith("/workflows") || pathname.startsWith("/workflow-files"),
      count: waiting,
    },
    { label: "Library", to: "/library", active: pathname.startsWith("/library") },
    { label: "Scripts", to: "/scripts", active: pathname.startsWith("/scripts") },
    { label: "Rules", to: "/rules", active: pathname.startsWith("/rules") },
    { label: "Settings", to: "/settings", active: pathname.startsWith("/settings") },
  ];
  return (
    <AppShell
      header={{ height: 56 }}
      navbar={{ width: 200, breakpoint: "sm", collapsed: { mobile: !menuOpen } }}
      padding={{ base: "xs", sm: "md" }}
    >
      <AppShell.Header>
        <Group h="100%" px={{ base: "xs", sm: "md" }} justify="space-between" wrap="nowrap">
          <Group gap="xs" wrap="nowrap">
            <Burger
              opened={menuOpen}
              onClick={() => {
                setMenuAt(menuOpen ? null : pathname);
              }}
              hiddenFrom="sm"
              size="sm"
              aria-label={menuOpen ? "Close menu" : "Open menu"}
              data-testid="nav-burger"
            />
            <Title order={3}>Rifferr</Title>
          </Group>
          <Group gap="sm" wrap="nowrap">
            <UndoDecisionButton />
            <Select
              aria-label="Profile"
              data-testid="profile"
              placeholder="No profile"
              data={profiles.map((p) => ({
                value: p.name,
                label: p.error === null ? p.name : `${p.name} (can't load)`,
                disabled: p.error !== null,
              }))}
              value={profile}
              onChange={(v) => {
                if (v !== null) setProfile(v);
              }}
              allowDeselect={false}
              w={{ base: 130, sm: 220 }}
            />
            <AccountMenu />
          </Group>
        </Group>
      </AppShell.Header>
      {/* Scrolls when the folded-out workflow list makes the nav taller than the window. */}
      <AppShell.Navbar p="xs" style={{ overflowY: "auto" }}>
        {nav.map((n) => {
          const sub = n.to === "/workflows" && workflows.length > 0;
          return (
            <NavLink
              key={n.to}
              component={Link}
              to={withProfile(n.to, profile)}
              label={n.label}
              active={n.active && (!sub || openWorkflow === null)}
              opened={sub && reviewOpen}
              // Mantine cancels the click of a NavLink with children to fold it; this entry
              // folds with its own toggle, so a click on it goes to its page instead.
              onClick={
                sub
                  ? (e: React.MouseEvent) => {
                      if (e.button !== 0 || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey)
                        return;
                      void navigate(withProfile(n.to, profile));
                    }
                  : undefined
              }
              // The count badge is not a chevron: it must not turn (Mantine turns a
              // NavLink's right section when it has children).
              disableRightSectionRotation
              rightSection={
                n.count !== undefined && (n.count > 0 || sub) ? (
                  <Group gap={4} wrap="nowrap">
                    {n.count > 0 && (
                      <Badge size="sm" data-testid="review-count">
                        {n.count}
                      </Badge>
                    )}
                    {sub && (
                      <ActionIcon
                        size="sm"
                        variant="subtle"
                        color="gray"
                        aria-label={reviewOpen ? "Hide workflows" : "Show workflows"}
                        data-testid="review-toggle"
                        onClick={(e) => {
                          e.preventDefault();
                          e.stopPropagation();
                          setReviewOpen(!reviewOpen);
                        }}
                      >
                        <span
                          style={{
                            display: "inline-block",
                            transform: reviewOpen ? "rotate(90deg)" : undefined,
                            transition: "transform 150ms",
                          }}
                        >
                          ›
                        </span>
                      </ActionIcon>
                    )}
                  </Group>
                ) : undefined
              }
            >
              {sub
                ? workflows.map((w) => (
                    <NavLink
                      key={w.name}
                      component={Link}
                      to={workflowLink(profile, w.name)}
                      label={w.name || "Other"}
                      active={n.active && openWorkflow === w.name}
                      data-testid="review-workflow-link"
                      rightSection={
                        <Badge
                          size="sm"
                          variant="light"
                          color={w.count === 0 ? "gray" : undefined}
                          data-testid="review-workflow-count"
                        >
                          {w.count}
                        </Badge>
                      }
                    />
                  ))
                : undefined}
            </NavLink>
          );
        })}
      </AppShell.Navbar>
      <AppShell.Main>{children}</AppShell.Main>
    </AppShell>
  );
}

/** A boolean remembered in this browser (a per-viewer convenience; works without storage). */
function useStoredFlag(key: string, fallback: boolean): [boolean, (v: boolean) => void] {
  const [value, setValue] = useState(() => {
    try {
      const raw = localStorage.getItem(key);
      return raw === null ? fallback : raw === "1";
    } catch {
      return fallback;
    }
  });
  const set = (v: boolean) => {
    setValue(v);
    try {
      localStorage.setItem(key, v ? "1" : "0");
    } catch {
      // storage blocked: the choice lasts until reload
    }
  };
  return [value, set];
}
