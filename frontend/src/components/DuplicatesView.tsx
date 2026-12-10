import React, { useState, useEffect } from "react";
import { Shield, CheckCircle, FileCheck, Layers, ChevronDown, RefreshCw } from "lucide-react";
import { api } from "../services/api";
import type { DuplicateGroup, DuplicateGroupsResponse } from "../services/api";
import { formatBytes, formatDate } from "../utils/formatters";

interface Props {
  onRefresh: () => void;
}

export const DuplicatesView: React.FC<Props> = ({ onRefresh }) => {
  const [mode, setMode] = useState<"exact" | "near" | "versions" | "archives">("exact");
  const [data, setData] = useState<DuplicateGroupsResponse | null>(null);
  const [groups, setGroups] = useState<DuplicateGroup[]>([]);
  const [isLoading, setIsLoading] = useState<boolean>(true);
  const [actingFileId, setActingFileId] = useState<number | null>(null);
  const [limit] = useState<number>(30);
  const [offset, setOffset] = useState<number>(0);

  const fetchDupes = async (currentMode: string, currentOffset: number, append = false) => {
    setIsLoading(true);
    try {
      const res = await api.getDuplicates(currentMode, limit, currentOffset);
      setData(res);
      if (append) {
        setGroups((prev) => [...prev, ...(res.groups || [])]);
      } else {
        setGroups(res.groups || []);
      }
    } catch (err: any) {
      console.error("Failed to fetch duplicates:", err);
    } finally {
      setIsLoading(false);
    }
  };

  useEffect(() => {
    setOffset(0);
    fetchDupes(mode, 0, false);
  }, [mode]);

  const handleLoadMore = () => {
    const nextOffset = offset + limit;
    setOffset(nextOffset);
    fetchDupes(mode, nextOffset, true);
  };

  const handleQuarantine = async (fileId: number) => {
    setActingFileId(fileId);
    try {
      await api.quarantineFile(fileId, 30);
      onRefresh();
      fetchDupes(mode, 0, false);
    } catch (err: any) {
      alert(`Error quarantining duplicate: ${err.message}`);
    } finally {
      setActingFileId(null);
    }
  };

  const totalGroups = data?.total_groups || 0;
  const totalDuplicateBytes = groups.reduce((acc, g) => {
    const dupesSize = (g.duplicates || []).reduce((dAcc, d) => dAcc + (d.size || 0), 0);
    return acc + dupesSize;
  }, 0);
  const totalDuplicatesCount = groups.reduce((acc, g) => acc + (g.duplicates || []).length, 0);

  const modeMeta = {
    exact: { title: "Exact Cryptographic Duplicates", desc: "Verified SHA-256 twins with smart path-ranked primary preservation." },
    near: { title: "Perceptual Near-Duplicate Photos", desc: "Grouped via dHash Hamming distance to catch resized, recompressed, and burst photos." },
    versions: { title: "Version Chains", desc: "Grouped versioned filenames (e.g. report.pdf, report_final.pdf) retaining the newest canonical copy." },
    archives: { title: "Semantic Archive Mirrors", desc: "Archives containing identical internal file manifests under different names or compression." },
  }[mode];

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 20 }}>
      {/* Mode Switcher Pills */}
      <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
        {[
          { id: "exact" as const, label: "Exact SHA-256 Twins" },
          { id: "near" as const, label: "Near-Duplicate Photos" },
          { id: "versions" as const, label: "Version Chains" },
          { id: "archives" as const, label: "Archive Mirrors" },
        ].map((pill) => (
          <button
            key={pill.id}
            onClick={() => setMode(pill.id)}
            style={{
              background: mode === pill.id ? "rgba(99, 102, 241, 0.2)" : "var(--bg-card)",
              border: `1px solid ${mode === pill.id ? "var(--accent-primary)" : "var(--border-subtle)"}`,
              color: mode === pill.id ? "#fff" : "var(--text-muted)",
              padding: "6px 14px",
              borderRadius: 20,
              fontSize: "0.82rem",
              fontWeight: 500,
              cursor: "pointer",
            }}
          >
            {pill.label}
          </button>
        ))}
      </div>

      {/* Header Stat Banner */}
      <div className="glass-panel" style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
        <div>
          <h3 style={{ fontFamily: "var(--font-display)", fontSize: "1.2rem", fontWeight: 700, marginBottom: 4 }}>
            {modeMeta.title}
          </h3>
          <p style={{ color: "var(--text-muted)", fontSize: "0.86rem" }}>
            {modeMeta.desc}
          </p>
        </div>
        <div style={{ textAlign: "right" }}>
          <div style={{ fontSize: "1.3rem", fontWeight: 800, color: "var(--accent-amber)" }}>
            {formatBytes(totalDuplicateBytes)} in view
          </div>
          <span style={{ fontSize: "0.76rem", color: "var(--text-subtle)", textTransform: "uppercase" }}>
            {totalDuplicatesCount} items across {totalGroups.toLocaleString()} clusters
          </span>
        </div>
      </div>

      {groups.length === 0 && !isLoading ? (
        <div className="glass-panel" style={{ textAlign: "center", padding: "48px 24px" }}>
          <CheckCircle size={42} style={{ color: "var(--accent-emerald)", margin: "0 auto 12px" }} />
          <h4 style={{ fontSize: "1.1rem", marginBottom: 6 }}>No clusters detected in this view</h4>
          <p style={{ color: "var(--text-muted)", fontSize: "0.88rem" }}>
            Run a fresh scan or check another similarity tab above.
          </p>
        </div>
      ) : (
        <div style={{ display: "flex", flexDirection: "column", gap: 16 }}>
          {groups.map((group, idx) => (
            <div key={group.hash || idx} className="glass-panel" style={{ padding: 20 }}>
              <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 14 }}>
                <div style={{ display: "flex", alignItems: "center", gap: 10 }}>
                  <Layers size={18} style={{ color: "var(--accent-cyan)" }} />
                  <span style={{ fontFamily: "var(--font-mono)", fontSize: "0.78rem", color: "var(--text-subtle)" }}>
                    Cluster: {(group.hash || "").substring(0, 20)}...
                  </span>
                </div>
                <span className="badge badge-amber">
                  {formatBytes(group.primary?.size || 0)} keeper
                </span>
              </div>

              <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 16 }}>
                {group.primary && (
                  <div style={{
                    background: "rgba(16, 185, 129, 0.08)",
                    border: "1px solid rgba(16, 185, 129, 0.3)",
                    borderRadius: 12,
                    padding: 14
                  }}>
                    <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 8 }}>
                      <span className="badge badge-emerald">
                        <FileCheck size={12} /> Primary (Kept)
                      </span>
                      <span style={{ fontSize: "0.76rem", color: "var(--text-subtle)" }}>
                        {group.primary.width && group.primary.height ? `${group.primary.width}x${group.primary.height} • ` : ""}
                        {formatDate(group.primary.modified_at)}
                      </span>
                    </div>
                    <div style={{ fontWeight: 600, fontSize: "0.92rem", marginBottom: 4, wordBreak: "break-all" }}>
                      {group.primary.filename}
                    </div>
                    <div style={{ fontFamily: "var(--font-mono)", fontSize: "0.72rem", color: "var(--text-muted)", wordBreak: "break-all" }}>
                      {group.primary.path}
                    </div>
                  </div>
                )}

                <div style={{ display: "flex", flexDirection: "column", gap: 10 }}>
                  {(group.duplicates || []).map((dup) => (
                    <div
                      key={dup.id}
                      style={{
                        background: "rgba(244, 63, 94, 0.06)",
                        border: "1px solid rgba(244, 63, 94, 0.25)",
                        borderRadius: 12,
                        padding: 14,
                        display: "flex",
                        flexDirection: "column",
                        gap: 8
                      }}
                    >
                      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
                        <span className="badge badge-rose">
                          {mode === "exact" ? "Redundant Copy" : `${formatBytes(dup.size)}`}
                        </span>
                        <button
                          className="btn btn-danger btn-sm"
                          onClick={() => handleQuarantine(dup.id)}
                          disabled={actingFileId === dup.id}
                        >
                          <Shield size={13} /> Quarantine
                        </button>
                      </div>

                      <div style={{ fontWeight: 600, fontSize: "0.92rem", wordBreak: "break-all" }}>
                        {dup.filename}
                      </div>
                      {dup.details && (
                        <div style={{ fontSize: "0.78rem", color: "var(--text-muted)" }}>{dup.details}</div>
                      )}
                      <div style={{ fontFamily: "var(--font-mono)", fontSize: "0.72rem", color: "var(--text-muted)", wordBreak: "break-all" }}>
                        {dup.path}
                      </div>
                    </div>
                  ))}
                </div>
              </div>
            </div>
          ))}

          {groups.length < totalGroups && (
            <div style={{ textAlign: "center", marginTop: 12 }}>
              <button
                className="btn btn-secondary"
                onClick={handleLoadMore}
                disabled={isLoading}
                style={{ padding: "10px 24px" }}
              >
                {isLoading ? (
                  <>
                    <RefreshCw size={14} className="status-dot scanning" /> Loading more clusters...
                  </>
                ) : (
                  <>
                    <ChevronDown size={16} /> Load Next 30 Clusters ({totalGroups - groups.length} remaining)
                  </>
                )}
              </button>
            </div>
          )}
        </div>
      )}
    </div>
  );
};

