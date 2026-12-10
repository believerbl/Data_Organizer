import React, { useState } from "react";
import { Sparkles, Send, Bot, User, ThumbsUp, ThumbsDown, Shield, Wrench } from "lucide-react";
import { api } from "../services/api";
import type { AIStatus, ChatProposal } from "../services/api";
import { formatBytes } from "../utils/formatters";

interface Message {
  id: string;
  sender: "user" | "ai";
  text: string;
  timestamp: string;
  turnId?: string | null;
  engineMode?: string;
  toolTrace?: Array<{ tool: string; input: string; duration_ms?: number }>;
  proposals?: ChatProposal[];
  feedbackSent?: "accepted" | "rejected";
}

interface Props {
  onRefresh?: () => void;
  aiStatus?: AIStatus | null;
}

export const AdvisorView: React.FC<Props> = ({ onRefresh, aiStatus }) => {
  const [sessionId] = useState<string>(() => `ui-${Date.now()}`);
  const [messages, setMessages] = useState<Message[]>([
    {
      id: "intro",
      sender: "ai",
      text: "Hello! I am **Data Organizer's Storage Advisor**, powered by **Augmented Jackdaw (AJ)** running locally in sandboxed read/propose mode.\n\nTry asking:\n- *'Can I free 10 GB?'*\n- *'Show me everything related to my Python projects'*\n- *'Why are you recommending these deletions?'*\n- *'Which files are backed up elsewhere?'*",
      timestamp: "Just now",
    },
  ]);
  const [input, setInput] = useState("");
  const [isLoading, setIsLoading] = useState(false);

  const quickQuestions = [
    "Can I free 10 GB?",
    "Show my Python projects",
    "Why are you recommending these?",
    "Which important files lack backup?",
  ];

  const handleSend = async (messageText?: string) => {
    const textToSend = messageText || input;
    if (!textToSend.trim() || isLoading) return;

    const userMsg: Message = {
      id: Date.now().toString(),
      sender: "user",
      text: textToSend,
      timestamp: new Date().toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" }),
    };

    setMessages((prev) => [...prev, userMsg]);
    if (!messageText) setInput("");
    setIsLoading(true);

    try {
      const res = await api.sendChatMessage(textToSend, sessionId);
      const aiMsg: Message = {
        id: (Date.now() + 1).toString(),
        sender: "ai",
        text: res.response,
        timestamp: new Date().toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" }),
        turnId: res.turn_id,
        engineMode: res.engine_mode,
        toolTrace: res.tool_trace,
        proposals: res.proposals,
      };
      setMessages((prev) => [...prev, aiMsg]);
    } catch (err: any) {
      const errorMsg: Message = {
        id: (Date.now() + 1).toString(),
        sender: "ai",
        text: `I ran into an issue querying the index: ${err.message}. Please verify the backend service is running.`,
        timestamp: new Date().toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" }),
      };
      setMessages((prev) => [...prev, errorMsg]);
    } finally {
      setIsLoading(false);
    }
  };

  const handleFeedback = async (msgId: string, turnId: string | null | undefined, outcome: "accepted" | "rejected") => {
    if (!turnId) return;
    try {
      await api.sendChatFeedback(turnId, outcome);
      setMessages((prev) =>
        prev.map((m) => (m.id === msgId ? { ...m, feedbackSent: outcome } : m))
      );
    } catch (err) {
      console.error("Failed to send AJ feedback:", err);
    }
  };

  const handleQuarantineProposal = async (fileId: number) => {
    if (!window.confirm("Move this AJ-proposed file to 30-day Quarantine?")) return;
    await api.quarantineFile(fileId, 30);
    onRefresh?.();
  };

  const escapeHtml = (s: string) =>
    s
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");

  const renderFormattedText = (rawText: string) => {
    const lines = rawText.split("\n");
    return lines.map((line, idx) => {
      let formatted = escapeHtml(line);
      formatted = formatted.replace(/\*\*(.*?)\*\*/g, "<strong>$1</strong>");
      formatted = formatted.replace(
        /`([^`]+)`/g,
        "<code style='background:rgba(255,255,255,0.08);padding:2px 6px;border-radius:4px;font-family:var(--font-mono);font-size:0.85em'>$1</code>"
      );
      formatted = formatted.replace(/\*(.*?)\*/g, "<em>$1</em>");

      return (
        <span
          key={idx}
          style={{ display: "block", minHeight: line.trim() === "" ? 12 : undefined }}
          dangerouslySetInnerHTML={{ __html: formatted }}
        />
      );
    });
  };

  return (
    <div className="chat-window">
      <div style={{
        display: "flex",
        justifyContent: "space-between",
        alignItems: "center",
        padding: "8px 14px",
        borderBottom: "1px solid var(--border-subtle)",
        fontSize: "0.78rem",
        color: "var(--text-muted)",
      }}>
        <span>
          AI Core: <strong>{aiStatus?.aj_available ? "Augmented Jackdaw (AJ) • Sandboxed" : "Local Evidence Synthesizer"}</strong>
        </span>
        <span>
          VRAM: <strong>{aiStatus?.vram_state || "idle"}</strong>
        </span>
      </div>

      <div className="chat-messages">
        {messages.map((m) => (
          <div
            key={m.id}
            className={`message-bubble ${m.sender === "user" ? "message-user" : "message-ai"}`}
          >
            <div style={{ display: "flex", alignItems: "center", gap: 8, marginBottom: 6, fontSize: "0.76rem", opacity: 0.8 }}>
              {m.sender === "user" ? <User size={13} /> : <Bot size={13} style={{ color: "var(--accent-cyan)" }} />}
              <span>
                {m.sender === "user"
                  ? "You"
                  : m.engineMode === "aj_local_gguf"
                  ? "AJ Storage Agent (GGUF)"
                  : "Storage Advisor AI"}
              </span>
              <span style={{ marginLeft: "auto" }}>{m.timestamp}</span>
            </div>
            <div>{renderFormattedText(m.text)}</div>

            {/* Tool trace chips */}
            {m.toolTrace && m.toolTrace.length > 0 && (
              <div style={{ display: "flex", gap: 6, flexWrap: "wrap", marginTop: 8 }}>
                {m.toolTrace.map((t, i) => (
                  <span key={i} className="badge badge-cyan" style={{ fontSize: "0.7rem" }}>
                    <Wrench size={10} /> {t.tool}
                  </span>
                ))}
              </div>
            )}

            {/* Structured AJ quarantine proposals */}
            {m.proposals && m.proposals.length > 0 && (
              <div style={{ display: "flex", flexDirection: "column", gap: 8, marginTop: 10 }}>
                {m.proposals.map((p, i) => (
                  <div key={i} style={{
                    background: "rgba(99, 102, 241, 0.12)",
                    border: "1px solid rgba(99, 102, 241, 0.3)",
                    borderRadius: 8,
                    padding: "8px 12px",
                    fontSize: "0.8rem",
                    display: "flex",
                    justifyContent: "space-between",
                    alignItems: "center",
                    gap: 10,
                  }}>
                    <div>
                      <strong>[{p.action}] {p.filename || p.path}</strong> ({Math.round(p.confidence * 100)}%)
                      {p.size ? ` • ${formatBytes(p.size)}` : ""}
                      <div style={{ color: "var(--text-muted)", fontSize: "0.74rem" }}>{p.reason}</div>
                    </div>
                    {p.file_id && (
                      <button className="btn btn-danger btn-sm" onClick={() => handleQuarantineProposal(p.file_id!)}>
                        <Shield size={12} /> Quarantine
                      </button>
                    )}
                  </div>
                ))}
              </div>
            )}

            {/* Feedback buttons for AJ continuous QLoRA learning */}
            {m.sender === "ai" && m.turnId && (
              <div style={{ display: "flex", gap: 8, marginTop: 8, alignItems: "center", fontSize: "0.74rem", color: "var(--text-subtle)" }}>
                <span>Train AJ from this answer:</span>
                <button
                  className="btn btn-secondary btn-sm"
                  disabled={Boolean(m.feedbackSent)}
                  onClick={() => handleFeedback(m.id, m.turnId, "accepted")}
                  style={{ opacity: m.feedbackSent === "accepted" ? 1 : 0.8 }}
                >
                  <ThumbsUp size={12} /> {m.feedbackSent === "accepted" ? "Helpful (Logged)" : "Helpful"}
                </button>
                <button
                  className="btn btn-secondary btn-sm"
                  disabled={Boolean(m.feedbackSent)}
                  onClick={() => handleFeedback(m.id, m.turnId, "rejected")}
                  style={{ opacity: m.feedbackSent === "rejected" ? 1 : 0.8 }}
                >
                  <ThumbsDown size={12} /> {m.feedbackSent === "rejected" ? "Flagged" : "Inaccurate"}
                </button>
              </div>
            )}
          </div>
        ))}
        {isLoading && (
          <div className="message-bubble message-ai" style={{ display: "flex", alignItems: "center", gap: 8 }}>
            <Sparkles size={16} className="status-dot scanning" />
            <span style={{ fontSize: "0.85rem", color: "var(--text-muted)" }}>Querying SQLite, FTS5 & AJ RAG evidence...</span>
          </div>
        )}
      </div>

      <div className="quick-prompts">
        {quickQuestions.map((q, idx) => (
          <button
            key={idx}
            className="prompt-pill"
            onClick={() => handleSend(q)}
            disabled={isLoading}
          >
            {q}
          </button>
        ))}
      </div>

      <div className="chat-input-area">
        <input
          type="text"
          id="chat-input-field"
          className="chat-input"
          value={input}
          onChange={(e) => setInput(e.target.value)}
          onKeyDown={(e) => e.key === "Enter" && handleSend()}
          placeholder="Ask anything about your files, backups, projects, or space recovery..."
          disabled={isLoading}
        />
        <button
          id="chat-send-btn"
          className="btn btn-primary"
          onClick={() => handleSend()}
          disabled={isLoading || !input.trim()}
        >
          <Send size={16} />
        </button>
      </div>
    </div>
  );
};

