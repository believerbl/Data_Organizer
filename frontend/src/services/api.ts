const API_BASE = "http://127.0.0.1:8000/api";

export interface DriveInfo {
  drive: string;
  device?: string;
  fstype?: string;
  total_bytes: number;
  used_bytes: number;
  free_bytes: number;
  percent_used: number;
}

export interface HealthStats {
  overall_health_score: number;
  sub_scores: {
    capacity: number;
    duplicates: number;
    junk_cleanliness: number;
    organization: number;
    safety: number;
  };
  disk: {
    total_bytes: number;
    used_bytes: number;
    free_bytes: number;
    percent_used: number;
    drives?: DriveInfo[];
  };
  indexed: {
    total_files: number;
    total_bytes: number;
    duplicate_bytes: number;
    duplicate_groups_count?: number;
    near_duplicate_groups_count?: number;
    version_chain_groups_count?: number;
    archive_mirror_groups_count?: number;
    junk_bytes: number;
    protected_files_count: number;
    backed_up_count?: number;
    project_count?: number;
    semantic_indexed_count?: number;
    quarantined_count: number;
    quarantined_bytes: number;
    pending_recommendations_count: number;
    potential_savings_bytes: number;
  };
}

export interface Recommendation {
  id: number;
  file_id: number;
  recommendation_type: string;
  group_key: string;
  title: string;
  reason: string;
  confidence: number;
  potential_saving_bytes: number;
  status: string;
  created_at: number;
  confirmation_tier?: string;
  has_verified_backup?: number;
  path: string;
  filename: string;
  size: number;
  modified_at: number;
  category: string;
  deletion_risk: string;
  importance_score: number;
  project_root?: string | null;
  is_backed_up?: number;
  backup_locations?: string | null;
}

export interface RecommendationsResponse {
  total_count: number;
  total_savings_bytes: number;
  limit: number;
  offset: number;
  items: Recommendation[];
}

export interface DuplicateFileEntry {
  id: number;
  path: string;
  filename: string;
  size: number;
  created_at: number;
  modified_at: number;
  category?: string;
  deletion_risk?: string;
  width?: number | null;
  height?: number | null;
  details?: string | null;
  confidence?: number;
}

export interface DuplicateGroup {
  hash: string;
  mode?: string;
  total_size: number;
  primary: DuplicateFileEntry | null;
  duplicates: DuplicateFileEntry[];
}

export interface DuplicateGroupsResponse {
  total_groups: number;
  limit: number;
  offset: number;
  mode?: string;
  groups: DuplicateGroup[];
}

export interface QuarantineItem {
  id: number;
  file_id: number;
  original_path: string;
  quarantine_path: string;
  file_size: number;
  quarantined_at: number;
  retention_days: number;
  purge_at: number;
  file_hash: string;
  status: string;
}

export interface ProjectSummary {
  project_root: string;
  name: string;
  file_count: number;
  total_bytes: number;
  active_bytes: number;
  build_bytes: number;
  backed_up_files: number;
  related_external_count: number;
  related_external_bytes: number;
}

export interface AIStatus {
  aj_available: boolean;
  profile: string;
  capability_mode: string;
  os_control_enabled: boolean;
  model_loaded: boolean;
  model_exists?: boolean;
  loaded_adapter?: string | null;
  vram_state: string;
  training_active: boolean;
  storage_memory_count: number;
}

export interface NotificationItem {
  id: number;
  digest_type: string;
  title: string;
  summary: string;
  potential_savings_bytes: number;
  status: string;
  created_at: number;
}

export interface AutomationStatus {
  enabled: boolean;
  cadence_mode: "weekly" | "daily";
  idle_seconds: number;
  idle_threshold_seconds: number;
  system_ready: boolean;
  readiness_reason: string;
  last_run_at: number | null;
}

export interface ChatProposal {
  file_id?: number;
  filename?: string;
  size?: number;
  path: string;
  action: string;
  confidence: number;
  reason: string;
  status: string;
}

export interface ChatResponse {
  response: string;
  type: string;
  potential_savings?: number;
  engine_mode?: string;
  turn_id?: string | null;
  session_id?: string;
  tool_trace?: Array<{ tool: string; input: string; duration_ms?: number }>;
  proposals?: ChatProposal[];
}

export interface TargetItem {
  path: string;
  label: string;
  total_bytes?: number;
  free_bytes?: number;
  used_bytes?: number;
  percent_used?: number;
}

export interface ScanTargetsResponse {
  drives: TargetItem[];
  user_folders: TargetItem[];
  default_targets: string[];
}

export interface ScanStatusResponse {
  is_scanning: boolean;
  current_step: string;
  progress_percent: number;
  current_index: number;
  total_files: number;
  current_file: string;
  last_result?: any;
  error?: string | null;
}

export const api = {
  async getStats(): Promise<HealthStats> {
    const res = await fetch(`${API_BASE}/stats`);
    if (!res.ok) throw new Error("Failed to fetch stats");
    return res.json();
  },

  async getTargets(): Promise<ScanTargetsResponse> {
    const res = await fetch(`${API_BASE}/scan/targets`);
    if (!res.ok) throw new Error("Failed to fetch scan targets");
    return res.json();
  },

  async startScan(targets: string[], max_files?: number): Promise<{ success: boolean; already_running?: boolean; message: string; status: ScanStatusResponse }> {
    const res = await fetch(`${API_BASE}/scan/start`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ targets, max_files }),
    });
    if (!res.ok) throw new Error("Scan request failed");
    return res.json();
  },

  async getScanStatus(): Promise<ScanStatusResponse> {
    const res = await fetch(`${API_BASE}/scan/status`);
    if (!res.ok) throw new Error("Failed to fetch scan status");
    return res.json();
  },

  async getRecommendations(groupKey?: string, limit = 50, offset = 0): Promise<RecommendationsResponse> {
    const params = new URLSearchParams();
    if (groupKey && groupKey !== "all") params.append("group_key", groupKey);
    params.append("limit", limit.toString());
    params.append("offset", offset.toString());

    const res = await fetch(`${API_BASE}/recommendations?${params.toString()}`);
    if (!res.ok) throw new Error("Failed to fetch recommendations");
    return res.json();
  },

  async quarantineFile(fileId: number, retentionDays = 30): Promise<any> {
    const res = await fetch(`${API_BASE}/recommendations/quarantine`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ file_id: fileId, retention_days: retentionDays }),
    });
    if (!res.ok) throw new Error("Failed to quarantine file");
    return res.json();
  },

  async quarantineBatch(fileIds: number[], retentionDays = 30): Promise<any> {
    const res = await fetch(`${API_BASE}/recommendations/quarantine-batch`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ file_ids: fileIds, retention_days: retentionDays }),
    });
    if (!res.ok) throw new Error("Batch quarantine failed");
    return res.json();
  },

  async dismissRecommendation(recId: number): Promise<any> {
    const res = await fetch(`${API_BASE}/recommendations/dismiss/${recId}`, {
      method: "POST",
    });
    return res.json();
  },

  async getDuplicates(mode = "exact", limit = 30, offset = 0): Promise<DuplicateGroupsResponse> {
    const res = await fetch(`${API_BASE}/duplicates?mode=${encodeURIComponent(mode)}&limit=${limit}&offset=${offset}`);
    if (!res.ok) throw new Error("Failed to fetch duplicates");
    return res.json();
  },

  async getProjects(limit = 12): Promise<{ projects: ProjectSummary[] }> {
    const res = await fetch(`${API_BASE}/projects?limit=${limit}`);
    if (!res.ok) throw new Error("Failed to fetch projects");
    return res.json();
  },

  async getQuarantine(): Promise<QuarantineItem[]> {
    const res = await fetch(`${API_BASE}/quarantine`);
    if (!res.ok) throw new Error("Failed to fetch quarantine list");
    return res.json();
  },

  async restoreQuarantine(quarantineId: number): Promise<any> {
    const res = await fetch(`${API_BASE}/quarantine/restore`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ quarantine_id: quarantineId }),
    });
    if (!res.ok) throw new Error("Failed to restore file");
    return res.json();
  },

  async purgeQuarantine(quarantineId: number): Promise<any> {
    const res = await fetch(`${API_BASE}/quarantine/purge`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ quarantine_id: quarantineId }),
    });
    if (!res.ok) throw new Error("Failed to purge file");
    return res.json();
  },

  async sendChatMessage(message: string, sessionId?: string): Promise<ChatResponse> {
    const res = await fetch(`${API_BASE}/chat`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ message, session_id: sessionId }),
    });
    if (!res.ok) throw new Error("Chat request failed");
    return res.json();
  },

  async sendChatFeedback(turnId: string, outcome: "accepted" | "rejected" | "corrected"): Promise<any> {
    const res = await fetch(`${API_BASE}/chat/feedback`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ turn_id: turnId, outcome }),
    });
    if (!res.ok) throw new Error("Feedback submission failed");
    return res.json();
  },

  async getAIStatus(): Promise<AIStatus> {
    const res = await fetch(`${API_BASE}/ai/status`);
    if (!res.ok) throw new Error("Failed to fetch AI status");
    return res.json();
  },

  async evictAIVram(): Promise<any> {
    const res = await fetch(`${API_BASE}/ai/vram/evict`, { method: "POST" });
    return res.json();
  },

  async getNotifications(): Promise<{ notifications: NotificationItem[] }> {
    const res = await fetch(`${API_BASE}/notifications`);
    if (!res.ok) throw new Error("Failed to fetch notifications");
    return res.json();
  },

  async updateNotificationStatus(notifId: number, status: "READ" | "IGNORED" | "ACTED"): Promise<any> {
    const res = await fetch(`${API_BASE}/notifications/${notifId}/status`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ status }),
    });
    return res.json();
  },

  async getAutomationStatus(): Promise<AutomationStatus> {
    const res = await fetch(`${API_BASE}/automation/status`);
    if (!res.ok) throw new Error("Failed to fetch automation status");
    return res.json();
  },

  async setAutomationCadence(cadenceMode: "weekly" | "daily"): Promise<any> {
    const res = await fetch(`${API_BASE}/automation/cadence`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ cadence_mode: cadenceMode }),
    });
    return res.json();
  },

  async runAutomationNow(): Promise<any> {
    const res = await fetch(`${API_BASE}/automation/run-now`, { method: "POST" });
    return res.json();
  },
};

