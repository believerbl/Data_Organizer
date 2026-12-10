import { useState, useEffect, useCallback, useRef } from "react";
import { Navbar } from "./components/Navbar";
import { OverviewView } from "./components/OverviewView";
import { RecommendationsView } from "./components/RecommendationsView";
import { DuplicatesView } from "./components/DuplicatesView";
import { QuarantineView } from "./components/QuarantineView";
import { AdvisorView } from "./components/AdvisorView";
import { api } from "./services/api";
import type {
  HealthStats,
  QuarantineItem,
  ScanTargetsResponse,
  ScanStatusResponse,
  ProjectSummary,
  AIStatus,
  NotificationItem,
  AutomationStatus,
} from "./services/api";
import { FolderSync } from "lucide-react";

export function App() {
  const [currentTab, setCurrentTab] = useState<string>("overview");
  const [stats, setStats] = useState<HealthStats | null>(null);
  const [quarantineItems, setQuarantineItems] = useState<QuarantineItem[]>([]);
  const [scanTargets, setScanTargets] = useState<ScanTargetsResponse | null>(null);
  const [scanStatus, setScanStatus] = useState<ScanStatusResponse | null>(null);
  const [projects, setProjects] = useState<ProjectSummary[]>([]);
  const [aiStatus, setAiStatus] = useState<AIStatus | null>(null);
  const [notifications, setNotifications] = useState<NotificationItem[]>([]);
  const [automationStatus, setAutomationStatus] = useState<AutomationStatus | null>(null);
  const [isRefreshing, setIsRefreshing] = useState<boolean>(false);
  const [backendError, setBackendError] = useState<string | null>(null);

  const prevIsScanning = useRef(false);

  const loadAllData = useCallback(async () => {
    setIsRefreshing(true);
    setBackendError(null);
    try {
      const [statsData, quarData, targetsData, statusData, projData, aiData, notifData, autoData] = await Promise.all([
        api.getStats().catch(() => null),
        api.getQuarantine().catch(() => []),
        api.getTargets().catch(() => ({ drives: [], user_folders: [], default_targets: [] })),
        api.getScanStatus().catch(() => null),
        api.getProjects(8).catch(() => ({ projects: [] })),
        api.getAIStatus().catch(() => null),
        api.getNotifications().catch(() => ({ notifications: [] })),
        api.getAutomationStatus().catch(() => null),
      ]);

      if (statsData) setStats(statsData);
      setQuarantineItems(quarData);
      if (targetsData) setScanTargets(targetsData);
      if (statusData) setScanStatus(statusData);
      setProjects(projData?.projects || []);
      if (aiData) setAiStatus(aiData);
      setNotifications(notifData?.notifications || []);
      if (autoData) setAutomationStatus(autoData);
    } catch (err: any) {
      setBackendError("Could not reach backend service at http://127.0.0.1:8000. Please start the backend.");
    } finally {
      setIsRefreshing(false);
    }
  }, []);

  useEffect(() => {
    loadAllData();
  }, [loadAllData]);

  // Global background scan polling loop (never stops when switching tabs)
  useEffect(() => {
    let intervalId: any = null;

    const pollStatus = async () => {
      try {
        const current = await api.getScanStatus();
        setScanStatus(current);

        if (prevIsScanning.current && !current.is_scanning) {
          loadAllData();
        }
        prevIsScanning.current = current.is_scanning;
      } catch (e) {
        // Backend temporarily busy
      }
    };

    if (scanStatus?.is_scanning) {
      intervalId = setInterval(pollStatus, 800);
    } else {
      intervalId = setInterval(pollStatus, 4000);
    }

    return () => {
      if (intervalId) clearInterval(intervalId);
    };
  }, [scanStatus?.is_scanning, loadAllData]);

  const handleStartScan = async (targets: string[]) => {
    try {
      const res = await api.startScan(targets);
      if (res.status) {
        setScanStatus(res.status);
      }
    } catch (err: any) {
      alert(`Scan failed to start: ${err.message}`);
    }
  };

  const renderActiveView = () => {
    switch (currentTab) {
      case "overview":
        return (
          <OverviewView
            stats={stats}
            scanTargets={scanTargets}
            scanStatus={scanStatus}
            projects={projects}
            aiStatus={aiStatus}
            notifications={notifications}
            automationStatus={automationStatus}
            onStartScan={handleStartScan}
            onRefresh={loadAllData}
            onNavigateToRecs={() => setCurrentTab("recommendations")}
          />
        );
      case "recommendations":
        return (
          <RecommendationsView
            onRefresh={loadAllData}
          />
        );
      case "duplicates":
        return (
          <DuplicatesView
            onRefresh={loadAllData}
          />
        );
      case "quarantine":
        return (
          <QuarantineView
            quarantineItems={quarantineItems}
            onRefresh={loadAllData}
          />
        );
      case "advisor":
        return <AdvisorView onRefresh={loadAllData} aiStatus={aiStatus} />;
      default:
        return null;
    }
  };

  const getTabTitle = () => {
    switch (currentTab) {
      case "overview": return { title: "Dashboard & Health", subtitle: "Continuous multi-drive storage evaluation, project intelligence, and AJ monitoring" };
      case "recommendations": return { title: "Recommendations Review Hub", subtitle: "Explainable AI recommendations backed by transparent confidence scores & backup checks" };
      case "duplicates": return { title: "Duplicate & Similarity Inspector", subtitle: "SHA-256 twins, near-duplicate photos, version chains, and archive mirrors" };
      case "quarantine": return { title: "Quarantine Vault", subtitle: "Safety net holding area with 30-day retention countdown and instant 1-click restore" };
      case "advisor": return { title: "Storage Advisor (Powered by AJ)", subtitle: "Sandboxed local LLM reasoning over SQLite, FTS5, and ChromaDB evidence" };
      default: return { title: "Data Organizer", subtitle: "" };
    }
  };

  const headerInfo = getTabTitle();

  const pendingRecsCount = stats?.indexed?.pending_recommendations_count || 0;
  const dupGroupsCount =
    (stats?.indexed?.duplicate_groups_count || 0) +
    (stats?.indexed?.near_duplicate_groups_count || 0) +
    (stats?.indexed?.version_chain_groups_count || 0) +
    (stats?.indexed?.archive_mirror_groups_count || 0);

  return (
    <div className="app-container">
      <Navbar
        currentTab={currentTab}
        onSelectTab={setCurrentTab}
        pendingRecsCount={pendingRecsCount}
        duplicatesCount={dupGroupsCount}
        quarantineCount={quarantineItems.length}
        isScanning={Boolean(scanStatus?.is_scanning)}
        onRefresh={loadAllData}
        isRefreshing={isRefreshing}
      />

      <main className="main-content">
        {scanStatus?.is_scanning && (
          <div style={{
            background: "linear-gradient(135deg, rgba(99, 102, 241, 0.2) 0%, rgba(6, 182, 212, 0.2) 100%)",
            border: "1px solid rgba(6, 182, 212, 0.4)",
            borderRadius: 14,
            padding: "14px 20px",
            marginBottom: 24,
            boxShadow: "0 6px 20px rgba(6, 182, 212, 0.15)"
          }}>
            <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 8 }}>
              <div style={{ display: "flex", alignItems: "center", gap: 10 }}>
                <FolderSync size={18} className="status-dot scanning" style={{ color: "var(--accent-cyan)" }} />
                <span style={{ fontWeight: 600, fontSize: "0.92rem" }}>
                  Intelligent Drive Scan in Progress ({scanStatus.progress_percent}%)
                </span>
              </div>
              <span style={{ fontSize: "0.82rem", color: "var(--text-muted)", fontFamily: "var(--font-mono)" }}>
                {scanStatus.current_index > 0 ? `${scanStatus.current_index.toLocaleString()} / ${scanStatus.total_files.toLocaleString()} files` : "Discovering files..."}
              </span>
            </div>

            <div style={{
              width: "100%",
              height: 6,
              background: "rgba(255, 255, 255, 0.1)",
              borderRadius: 3,
              overflow: "hidden"
            }}>
              <div style={{
                width: `${Math.min(100, Math.max(5, scanStatus.progress_percent))}%`,
                height: "100%",
                background: "var(--grad-primary)",
                borderRadius: 3,
                transition: "width 0.4s ease"
              }} />
            </div>

            {scanStatus.current_file && (
              <div style={{
                fontFamily: "var(--font-mono)",
                fontSize: "0.72rem",
                color: "var(--text-subtle)",
                marginTop: 6,
                whiteSpace: "nowrap",
                overflow: "hidden",
                textOverflow: "ellipsis"
              }}>
                Scanning: {scanStatus.current_file}
              </div>
            )}
          </div>
        )}

        <header className="content-header">
          <div>
            <h2>{headerInfo.title}</h2>
            <p>{headerInfo.subtitle}</p>
          </div>
        </header>

        {backendError && (
          <div style={{
            background: "rgba(244, 63, 94, 0.15)",
            border: "1px solid rgba(244, 63, 94, 0.35)",
            borderRadius: 12,
            padding: "16px 20px",
            color: "#ff6b81",
            marginBottom: 24,
            fontSize: "0.9rem"
          }}>
            <strong>Connection Warning:</strong> {backendError}
          </div>
        )}

        {renderActiveView()}
      </main>
    </div>
  );
}

export default App;

