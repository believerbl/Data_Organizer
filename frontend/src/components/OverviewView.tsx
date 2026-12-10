import React, { useState, useEffect } from "react";
import {
  ShieldCheck, HardDrive, Sparkles, FolderSync,
  ArrowRight, Play, Check, Database, Bot, Bell, FolderGit2
} from "lucide-react";
import { api } from "../services/api";
import type {
  HealthStats,
  ScanTargetsResponse,
  ScanStatusResponse,
  ProjectSummary,
  AIStatus,
  NotificationItem,
  AutomationStatus,
} from "../services/api";
import { formatBytes } from "../utils/formatters";

interface Props {
  stats: HealthStats | null;
  scanTargets: ScanTargetsResponse | null;
  scanStatus: ScanStatusResponse | null;
  projects?: ProjectSummary[];
  aiStatus?: AIStatus | null;
  notifications?: NotificationItem[];
  automationStatus?: AutomationStatus | null;
  onStartScan: (targets: string[]) => void;
  onRefresh: () => void;
  onNavigateToRecs: () => void;
}

export const OverviewView: React.FC<Props> = ({
  stats,
  scanTargets,
  scanStatus,
  projects = [],
  aiStatus,
  notifications = [],
  automationStatus,
  onStartScan,
  onRefresh,
  onNavigateToRecs,
}) => {
  const [selectedTargets, setSelectedTargets] = useState<string[]>([]);
  const [customPath, setCustomPath] = useState("");
  const [runningMaint, setRunningMaint] = useState(false);

  const isScanning = Boolean(scanStatus?.is_scanning);

  // Safely default to user folders (Downloads, Desktop, Documents, Pictures, Videos) rather than entire drives
  useEffect(() => {
    if (scanTargets && selectedTargets.length === 0) {
      const defaults =
        (scanTargets.default_targets && scanTargets.default_targets.length > 0
          ? scanTargets.default_targets
          : (scanTargets.user_folders || []).map((f) => f.path)) || [];
      setSelectedTargets(defaults);
    }
  }, [scanTargets]);

  const toggleTarget = (target: string) => {
    if (selectedTargets.includes(target)) {
      setSelectedTargets(selectedTargets.filter((t) => t !== target));
    } else {
      setSelectedTargets([...selectedTargets, target]);
    }
  };

  const selectAllTargets = () => {
    if (!scanTargets) return;
    const all = [
      ...(scanTargets.drives || []).map((d) => d.path),
      ...(scanTargets.user_folders || []).map((f) => f.path),
    ];
    if (selectedTargets.length === all.length) {
      setSelectedTargets([]);
    } else {
      setSelectedTargets(all);
    }
  };

  const handleStartScan = () => {
    const targetsToScan = [...selectedTargets];
    if (customPath.trim()) {
      targetsToScan.push(customPath.trim());
    }

    if (targetsToScan.length === 0) {
      alert("Please select at least one drive or folder to scan.");
      return;
    }

    onStartScan(targetsToScan);
  };

  const handleDigestAction = async (notifId: number, status: "READ" | "IGNORED" | "ACTED") => {
    await api.updateNotificationStatus(notifId, status);
    onRefresh();
    if (status === "ACTED") {
      onNavigateToRecs();
    }
  };

  const handleToggleCadence = async () => {
    const next = automationStatus?.cadence_mode === "daily" ? "weekly" : "daily";
    await api.setAutomationCadence(next);
    onRefresh();
  };

  const handleRunMaintenance = async () => {
    setRunningMaint(true);
    try {
      await api.runAutomationNow();
      onRefresh();
    } finally {
      setRunningMaint(false);
    }
  };

  const score = stats?.overall_health_score ?? 85;
  const circumference = 282.74;
  const strokeDashoffset = circumference - (score / 100) * circumference;
  const scoreColor = score >= 80 ? "var(--accent-emerald)" : score >= 60 ? "var(--accent-amber)" : "var(--accent-rose)";

  const potentialSavings = stats?.indexed?.potential_savings_bytes || 0;
  const pendingCount = stats?.indexed?.pending_recommendations_count || 0;
  const totalDiskBytes = stats?.disk?.total_bytes || 0;
  const usedDiskBytes = stats?.disk?.used_bytes || 0;
  const freeDiskBytes = stats?.disk?.free_bytes || 0;
  const overallPercent = stats?.disk?.percent_used ?? 0;
  const drivesList = stats?.disk?.drives || scanTargets?.drives || [];
  const unreadNotifications = notifications.filter((n) => n.status === "UNREAD");

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 24 }}>
      {/* Unread Proactive Storage Digest Banner */}
      {unreadNotifications.slice(0, 1).map((notif) => (
        <div
          key={notif.id}
          className="glass-panel"
          style={{
            border: "1px solid rgba(16, 185, 129, 0.35)",
            background: "rgba(16, 185, 129, 0.08)",
            display: "flex",
            justifyContent: "space-between",
            alignItems: "center",
            gap: 16,
            padding: "14px 20px",
          }}
        >
          <div style={{ display: "flex", alignItems: "center", gap: 12 }}>
            <Bell size={20} style={{ color: "var(--accent-emerald)" }} />
            <div>
              <div style={{ fontWeight: 700, fontSize: "0.95rem" }}>{notif.title}</div>
              <div style={{ fontSize: "0.82rem", color: "var(--text-muted)" }}>{notif.summary}</div>
            </div>
          </div>
          <div style={{ display: "flex", gap: 8 }}>
            <button className="btn btn-primary btn-sm" onClick={() => handleDigestAction(notif.id, "ACTED")}>
              Review
            </button>
            <button className="btn btn-secondary btn-sm" onClick={() => handleDigestAction(notif.id, "IGNORED")}>
              Dismiss
            </button>
          </div>
        </div>
      ))}

      {/* Quick Action Hero Banner */}
      {potentialSavings > 0 && (
        <div style={{
          background: "linear-gradient(135deg, rgba(99, 102, 241, 0.15) 0%, rgba(6, 182, 212, 0.15) 100%)",
          border: "1px solid rgba(99, 102, 241, 0.3)",
          borderRadius: 16,
          padding: "20px 24px",
          display: "flex",
          alignItems: "center",
          justifyContent: "space-between",
          boxShadow: "0 8px 30px rgba(99, 102, 241, 0.12)"
        }}>
          <div style={{ display: "flex", alignItems: "center", gap: 16 }}>
            <div style={{
              width: 48,
              height: 48,
              borderRadius: 12,
              background: "var(--grad-primary)",
              display: "flex",
              alignItems: "center",
              justifyContent: "center",
              color: "#fff"
            }}>
              <Sparkles size={24} />
            </div>
            <div>
              <h3 style={{ fontSize: "1.15rem", fontWeight: 700, marginBottom: 4 }}>
                Instant Recovery Candidate: {formatBytes(potentialSavings)}
              </h3>
              <p style={{ color: "var(--text-muted)", fontSize: "0.88rem" }}>
                Found {pendingCount.toLocaleString()} review candidates ({stats?.indexed?.project_count || 0} protected projects, {stats?.indexed?.backed_up_count || 0} backed-up copies).
              </p>
            </div>
          </div>
          <button
            id="hero-review-button"
            className="btn btn-primary"
            onClick={onNavigateToRecs}
          >
            Review Recommendations <ArrowRight size={16} />
          </button>
        </div>
      )}

      {/* Main Grid: Health Score & Multi-Drive Storage */}
      <div className="grid-2">
        {/* Health Score Card */}
        <div className="glass-panel">
          <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 20 }}>
            <div>
              <h3 style={{ fontFamily: "var(--font-display)", fontSize: "1.2rem", fontWeight: 700 }}>
                Storage Health
              </h3>
              <p style={{ color: "var(--text-muted)", fontSize: "0.82rem" }}>
                Real-time multi-dimensional digital entropy score
              </p>
            </div>
            <span className="badge badge-cyan">
              <ShieldCheck size={14} /> {aiStatus?.aj_available ? "AJ Core Linked" : "Evidence Mode"}
            </span>
          </div>

          <div className="health-gauge-container">
            <div className="radial-progress">
              <svg width="110" height="110">
                <circle className="radial-track" cx="55" cy="55" r="45" />
                <circle
                  className="radial-indicator"
                  cx="55"
                  cy="55"
                  r="45"
                  stroke={scoreColor}
                  strokeDasharray={circumference}
                  strokeDashoffset={strokeDashoffset}
                />
              </svg>
              <div className="gauge-center-text">
                <span className="score-value" style={{ color: scoreColor }}>{score}</span>
                <span className="score-label">Health</span>
              </div>
            </div>

            <div style={{ display: "flex", flexDirection: "column", gap: 8, flex: 1 }}>
              <div style={{ display: "flex", justifyContent: "space-between", fontSize: "0.84rem" }}>
                <span style={{ color: "var(--text-muted)" }}>Duplicates Cleanliness</span>
                <span style={{ fontWeight: 600 }}>{stats?.sub_scores?.duplicates ?? 100}/100</span>
              </div>
              <div style={{ display: "flex", justifyContent: "space-between", fontSize: "0.84rem" }}>
                <span style={{ color: "var(--text-muted)" }}>Junk / Installers Cleanliness</span>
                <span style={{ fontWeight: 600 }}>{stats?.sub_scores?.junk_cleanliness ?? 100}/100</span>
              </div>
              <div style={{ display: "flex", justifyContent: "space-between", fontSize: "0.84rem" }}>
                <span style={{ color: "var(--text-muted)" }}>Organization & Version Hygiene</span>
                <span style={{ fontWeight: 600 }}>{stats?.sub_scores?.organization ?? 85}/100</span>
              </div>
              <div style={{ display: "flex", justifyContent: "space-between", fontSize: "0.84rem" }}>
                <span style={{ color: "var(--text-muted)" }}>Drive Capacity Headroom</span>
                <span style={{ fontWeight: 600 }}>{stats?.sub_scores?.capacity ?? 80}/100</span>
              </div>
              <div style={{ display: "flex", justifyContent: "space-between", fontSize: "0.84rem" }}>
                <span style={{ color: "var(--text-muted)" }}>Backup & Protection Safety</span>
                <span style={{ fontWeight: 600, color: "var(--accent-emerald)" }}>{stats?.sub_scores?.safety ?? 90}/100</span>
              </div>
            </div>
          </div>
        </div>

        {/* Multi-Drive Storage Card */}
        <div className="glass-panel">
          <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 16 }}>
            <div>
              <h3 style={{ fontFamily: "var(--font-display)", fontSize: "1.2rem", fontWeight: 700 }}>
                Drive Storage ({drivesList.length} Connected)
              </h3>
              <p style={{ color: "var(--text-muted)", fontSize: "0.82rem" }}>
                Total system storage across all drives
              </p>
            </div>
            <span className="badge badge-emerald">
              <HardDrive size={14} /> Multi-Drive
            </span>
          </div>

          <div style={{ marginBottom: 14 }}>
            <div style={{ display: "flex", justifyContent: "space-between", marginBottom: 6, fontSize: "0.86rem" }}>
              <span style={{ fontWeight: 600 }}>
                Total System: {formatBytes(usedDiskBytes)} used of {formatBytes(totalDiskBytes)} ({formatBytes(freeDiskBytes)} free)
              </span>
              <span style={{ color: "var(--text-muted)", fontFamily: "var(--font-mono)" }}>
                {overallPercent.toFixed(1)}%
              </span>
            </div>
            <div style={{
              width: "100%",
              height: 10,
              background: "rgba(255, 255, 255, 0.08)",
              borderRadius: 5,
              overflow: "hidden"
            }}>
              <div style={{
                width: `${Math.min(100, Math.max(0, overallPercent))}%`,
                height: "100%",
                background: "var(--grad-primary)",
                borderRadius: 5
              }} />
            </div>
          </div>

          <div style={{ display: "flex", flexDirection: "column", gap: 10, marginTop: 12 }}>
            {drivesList.map((d: any, idx: number) => {
              const driveName = d.drive || d.path || `Drive ${idx + 1}`;
              const driveTotal = d.total_bytes || d.total || 0;
              const driveUsed = d.used_bytes || (driveTotal - (d.free_bytes || d.free || 0));
              const driveFree = d.free_bytes || d.free || 0;
              const drivePercent = d.percent_used || (driveTotal > 0 ? (driveUsed / driveTotal) * 100 : 0);

              return (
                <div key={driveName} style={{
                  background: "var(--bg-card-secondary)",
                  padding: "10px 14px",
                  borderRadius: 10,
                  border: "1px solid var(--border-subtle)"
                }}>
                  <div style={{ display: "flex", justifyContent: "space-between", fontSize: "0.84rem", marginBottom: 6 }}>
                    <span style={{ fontWeight: 600, display: "flex", alignItems: "center", gap: 6 }}>
                      <Database size={14} style={{ color: "var(--accent-cyan)" }} />
                      {driveName}
                    </span>
                    <span style={{ color: "var(--text-muted)", fontSize: "0.78rem" }}>
                      {formatBytes(driveFree)} free of {formatBytes(driveTotal)} ({drivePercent.toFixed(1)}%)
                    </span>
                  </div>
                  <div style={{
                    width: "100%",
                    height: 6,
                    background: "rgba(255, 255, 255, 0.06)",
                    borderRadius: 3,
                    overflow: "hidden"
                  }}>
                    <div style={{
                      width: `${Math.min(100, Math.max(0, drivePercent))}%`,
                      height: "100%",
                      background: drivePercent > 90 ? "var(--grad-danger)" : drivePercent > 75 ? "var(--grad-warm)" : "var(--grad-safe)",
                      borderRadius: 3
                    }} />
                  </div>
                </div>
              );
            })}
          </div>
        </div>
      </div>

      {/* AJ Core & Idle Automation Telemetry Strip */}
      <div className="glass-panel" style={{ display: "flex", justifyContent: "space-between", alignItems: "center", flexWrap: "wrap", gap: 14, padding: "16px 20px" }}>
        <div style={{ display: "flex", alignItems: "center", gap: 12 }}>
          <Bot size={20} style={{ color: "var(--accent-cyan)" }} />
          <div>
            <div style={{ fontWeight: 700, fontSize: "0.92rem" }}>
              AJ Core Engine: {aiStatus?.aj_available ? `Sandboxed (${aiStatus.profile})` : "Evidence Engine"}
            </div>
            <div style={{ fontSize: "0.78rem", color: "var(--text-muted)" }}>
              VRAM Lease: <strong>{aiStatus?.vram_state || "idle"}</strong> • Storage Memories: <strong>{aiStatus?.storage_memory_count || 0}</strong> • Semantic Files: <strong>{stats?.indexed?.semantic_indexed_count || 0}</strong> • Cadence: <strong>{automationStatus?.cadence_mode || "weekly"}</strong>
            </div>
          </div>
        </div>
        <div style={{ display: "flex", gap: 8 }}>
          <button className="btn btn-secondary btn-sm" onClick={handleToggleCadence}>
            Mode: {automationStatus?.cadence_mode === "daily" ? "Smart Daily" : "Weekly Digest"}
          </button>
          <button className="btn btn-secondary btn-sm" onClick={handleRunMaintenance} disabled={runningMaint}>
            {runningMaint ? "Running Digest..." : "Run Idle Check & Digest"}
          </button>
        </div>
      </div>

      {/* Project-Aware Intelligence Summary */}
      {projects.length > 0 && (
        <div className="glass-panel">
          <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 14 }}>
            <div>
              <h3 style={{ fontFamily: "var(--font-display)", fontSize: "1.1rem", fontWeight: 700, display: "flex", alignItems: "center", gap: 8 }}>
                <FolderGit2 size={18} style={{ color: "var(--accent-emerald)" }} /> Project-Aware Protection ({projects.length} Detected)
              </h3>
              <p style={{ color: "var(--text-muted)", fontSize: "0.82rem" }}>
                Active codebases are automatically guarded from deletion while separating regenerable build outputs.
              </p>
            </div>
          </div>
          <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fill, minmax(240px, 1fr))", gap: 10 }}>
            {projects.slice(0, 6).map((p) => (
              <div key={p.project_root} style={{
                background: "var(--bg-card-secondary)",
                border: "1px solid var(--border-subtle)",
                borderRadius: 10,
                padding: "12px 14px",
              }}>
                <div style={{ fontWeight: 700, fontSize: "0.9rem", marginBottom: 4 }}>{p.name}</div>
                <div style={{ fontSize: "0.75rem", color: "var(--text-muted)", marginBottom: 4 }}>
                  {p.file_count} files • Active: {formatBytes(p.active_bytes)} • Builds: {formatBytes(p.build_bytes)}
                </div>
                <div style={{ fontFamily: "var(--font-mono)", fontSize: "0.7rem", color: "var(--text-subtle)", overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
                  {p.project_root}
                </div>
              </div>
            ))}
          </div>
        </div>
      )}

      {/* Intelligent Multi-Drive Scanner */}
      <div className="glass-panel">
        <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 18, flexWrap: "wrap", gap: 12 }}>
          <div>
            <h3 style={{ fontFamily: "var(--font-display)", fontSize: "1.2rem", fontWeight: 700 }}>
              Intelligent Multi-Drive Scanner
            </h3>
            <p style={{ color: "var(--text-muted)", fontSize: "0.85rem" }}>
              Incremental scanning skips unchanged files automatically. Defaults safely to your user folders.
            </p>
          </div>
          <div style={{ display: "flex", gap: 10 }}>
            <button
              className="btn btn-secondary btn-sm"
              onClick={selectAllTargets}
              disabled={isScanning}
            >
              {selectedTargets.length > 0 ? "Toggle / Select All" : "Select All Targets"}
            </button>
            <button
              id="start-scan-btn"
              className="btn btn-primary"
              onClick={handleStartScan}
              disabled={isScanning}
            >
              {isScanning ? (
                <>
                  <FolderSync size={16} className="status-dot scanning" /> Scanning in background...
                </>
              ) : (
                <>
                  <Play size={16} /> Scan Selected ({selectedTargets.length})
                </>
              )}
            </button>
          </div>
        </div>

        {scanStatus?.error && (
          <div style={{
            background: "rgba(244, 63, 94, 0.15)",
            border: "1px solid rgba(244, 63, 94, 0.3)",
            borderRadius: 10,
            padding: "10px 14px",
            fontSize: "0.85rem",
            color: "var(--accent-rose)",
            marginBottom: 16
          }}>
            Scan Error: {scanStatus.error}
          </div>
        )}

        <div style={{ display: "flex", flexDirection: "column", gap: 18 }}>
          <div>
            <span style={{ fontSize: "0.78rem", color: "var(--accent-cyan)", textTransform: "uppercase", fontWeight: 700, letterSpacing: "0.06em", display: "block", marginBottom: 8 }}>
              Connected Drives (Optional Full Partition Scan):
            </span>
            <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fill, minmax(220px, 1fr))", gap: 10 }}>
              {(scanTargets?.drives || []).map((drive) => {
                const isChecked = selectedTargets.includes(drive.path);
                return (
                  <div
                    key={drive.path}
                    onClick={() => !isScanning && toggleTarget(drive.path)}
                    style={{
                      display: "flex",
                      alignItems: "center",
                      gap: 10,
                      padding: "12px 14px",
                      borderRadius: 12,
                      cursor: isScanning ? "not-allowed" : "pointer",
                      background: isChecked ? "rgba(99, 102, 241, 0.18)" : "var(--bg-card-secondary)",
                      border: `1px solid ${isChecked ? "var(--accent-primary)" : "var(--border-subtle)"}`,
                      color: isChecked ? "#fff" : "var(--text-muted)",
                      opacity: isScanning ? 0.7 : 1,
                      transition: "all 0.2s ease"
                    }}
                  >
                    <div style={{
                      width: 20,
                      height: 20,
                      borderRadius: 5,
                      background: isChecked ? "var(--accent-primary)" : "rgba(255, 255, 255, 0.08)",
                      display: "flex",
                      alignItems: "center",
                      justifyContent: "center",
                      color: "#fff"
                    }}>
                      {isChecked && <Check size={14} />}
                    </div>
                    <div>
                      <div style={{ fontWeight: 600, fontSize: "0.92rem" }}>
                        {drive.label || drive.path}
                      </div>
                      <div style={{ fontSize: "0.74rem", color: "var(--text-subtle)" }}>
                        Full Partition Indexing
                      </div>
                    </div>
                  </div>
                );
              })}
            </div>
          </div>

          {(scanTargets?.user_folders || []).length > 0 && (
            <div>
              <span style={{ fontSize: "0.78rem", color: "var(--accent-emerald)", textTransform: "uppercase", fontWeight: 700, letterSpacing: "0.06em", display: "block", marginBottom: 8 }}>
                Recommended User Folders (Default):
              </span>
              <div style={{ display: "flex", gap: 10, flexWrap: "wrap" }}>
                {(scanTargets?.user_folders || []).map((folder) => {
                  const isChecked = selectedTargets.includes(folder.path);
                  return (
                    <div
                      key={folder.path}
                      onClick={() => !isScanning && toggleTarget(folder.path)}
                      style={{
                        display: "flex",
                        alignItems: "center",
                        gap: 8,
                        padding: "8px 14px",
                        borderRadius: 10,
                        cursor: isScanning ? "not-allowed" : "pointer",
                        background: isChecked ? "rgba(16, 185, 129, 0.15)" : "var(--bg-card-secondary)",
                        border: `1px solid ${isChecked ? "var(--accent-emerald)" : "var(--border-subtle)"}`,
                        color: isChecked ? "#fff" : "var(--text-muted)",
                        opacity: isScanning ? 0.7 : 1,
                        fontSize: "0.86rem",
                        transition: "all 0.2s ease"
                      }}
                    >
                      <div style={{
                        width: 18,
                        height: 18,
                        borderRadius: 4,
                        background: isChecked ? "var(--accent-emerald)" : "rgba(255, 255, 255, 0.1)",
                        display: "flex",
                        alignItems: "center",
                        justifyContent: "center",
                        color: "#fff"
                      }}>
                        {isChecked && <Check size={12} />}
                      </div>
                      <span>{folder.label}</span>
                    </div>
                  );
                })}
              </div>
            </div>
          )}

          <div style={{ marginTop: 4 }}>
            <span style={{ fontSize: "0.82rem", color: "var(--text-subtle)", display: "block", marginBottom: 6 }}>
              Or enter custom folder path:
            </span>
            <input
              type="text"
              id="custom-path-input"
              value={customPath}
              onChange={(e) => setCustomPath(e.target.value)}
              placeholder="e.g. D:\MyProjects or C:\Users\Downloads"
              disabled={isScanning}
              style={{
                width: "100%",
                background: "var(--bg-card-secondary)",
                border: "1px solid var(--border-subtle)",
                borderRadius: 10,
                padding: "10px 14px",
                color: "#fff",
                fontSize: "0.88rem",
                outline: "none"
              }}
            />
          </div>
        </div>
      </div>
    </div>
  );
};

