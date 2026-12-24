import { FormEvent, useEffect, useState } from "react";
import { api, ConversationState } from "../api";

interface Props {
  initialAwb?: string;
}

const SAMPLE_PROMPTS = [
  "Tomorrow morning please",
  "Main ghar pe nahi tha, parso subah theek hai",
  "Address galat hai. Flat 302, Shanti Apartments, Sector 21, SBI ATM ke paas, pincode 411021",
  "Cash nahi hai, online payment link bhejo",
  "Yes, correct",
  "Haan sahi hai",
  "Give me 20% discount",
];

export default function CustomerChat({ initialAwb = "" }: Props) {
  const [awb, setAwb] = useState(initialAwb);
  const [reasonCode, setReasonCode] = useState("CUSTOMER_NOT_REACHABLE");
  const [language, setLanguage] = useState("en");
  const [useSandbox, setUseSandbox] = useState(false);
  const [conv, setConv] = useState<ConversationState | null>(null);
  const [text, setText] = useState("");
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");

  useEffect(() => {
    if (initialAwb) {
      setAwb(initialAwb);
      startConversation(initialAwb);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [initialAwb]);

  const startConversation = async (overrideAwb?: string) => {
    setError("");
    setLoading(true);
    try {
      const targetAwb = (overrideAwb ?? awb).trim();
      const data = await api.startChat(
        targetAwb
          ? { awb: targetAwb }
          : { reason_code: reasonCode, language, create_sandbox_ndr: useSandbox }
      );
      setConv(data);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to start chat");
    } finally {
      setLoading(false);
    }
  };

  const sendMessage = async (msgText?: string) => {
    if (!conv) return;
    const content = (msgText ?? text).trim();
    if (!content) return;
    setError("");
    setLoading(true);
    try {
      const data = await api.sendChat(conv.conversation_id, content);
      setConv(data);
      setText("");
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to send message");
    } finally {
      setLoading(false);
    }
  };

  const triggerReminder = async () => {
    if (!conv) return;
    setError("");
    setLoading(true);
    try {
      const data = await api.sendReminder(conv.conversation_id);
      setConv(data);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Reminder failed");
    } finally {
      setLoading(false);
    }
  };

  const triggerStopOption = async () => {
    if (!conv || conv.opted_out) return;
    setError("");
    setLoading(true);
    try {
      const data = await api.stopChat(conv.conversation_id);
      setConv(data);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Opt-out failed");
    } finally {
      setLoading(false);
    }
  };

  const onSubmit = (e: FormEvent) => {
    e.preventDefault();
    sendMessage();
  };

  return (
    <div className="chat-shell">
      <div className="card">
        <div className="toolbar" style={{ marginBottom: 0 }}>
          <input
            placeholder="Existing AWB (optional)"
            value={awb}
            onChange={(e) => setAwb(e.target.value)}
            style={{ width: 180 }}
          />
          <select value={reasonCode} onChange={(e) => setReasonCode(e.target.value)}>
            <option value="CUSTOMER_NOT_REACHABLE">CUSTOMER_NOT_REACHABLE</option>
            <option value="ADDRESS_ISSUE">ADDRESS_ISSUE</option>
            <option value="COD_NOT_READY">COD_NOT_READY</option>
            <option value="FUTURE_DELIVERY_REQUESTED">FUTURE_DELIVERY_REQUESTED</option>
            <option value="CUSTOMER_REFUSED">CUSTOMER_REFUSED</option>
          </select>
          <select value={language} onChange={(e) => setLanguage(e.target.value)}>
            <option value="en">English</option>
            <option value="hinglish">Hinglish</option>
            <option value="hi">Hindi (हिन्दी)</option>
            <option value="ta">Tamil (தமிழ்)</option>
          </select>
          <label style={{ fontSize: 13, display: "flex", alignItems: "center", gap: 5 }}>
            <input
              type="checkbox"
              checked={useSandbox}
              onChange={(e) => setUseSandbox(e.target.checked)}
            />
            Create live sandbox NDR
          </label>
          <button className="btn" onClick={() => startConversation()} disabled={loading}>
            {conv ? "New Chat" : "Start Chat"}
          </button>
        </div>
      </div>

      {error && <div className="error-banner">{error}</div>}

      {conv && (
        <>
          <div className="chat-box">
            <div className="chat-header">
              <div>
                <strong>{conv.awb}</strong>{" "}
                <span style={{ color: "var(--muted)", fontSize: 13 }}>
                  ({conv.language.toUpperCase()} • {conv.shipment?.reason_code})
                </span>
              </div>
              <div style={{ display: "flex", gap: 8, alignItems: "center" }}>
                <span
                  className={`badge badge-${conv.opted_out ? "opted_out" : conv.shipment?.resolution_status || "open"}`}
                >
                  {conv.opted_out ? "OPTED OUT" : conv.shipment?.tms_status || conv.state}
                </span>
                <button
                  className="btn btn-secondary"
                  style={{ fontSize: 12, padding: "4px 10px" }}
                  onClick={triggerReminder}
                  disabled={loading || conv.opted_out}
                >
                  Simulate No-Reply Reminder
                </button>
                <button
                  className="btn btn-danger"
                  style={{ fontSize: 12, padding: "4px 10px" }}
                  onClick={triggerStopOption}
                  disabled={loading || conv.opted_out}
                  title="Opt out of all future messages"
                >
                  {conv.opted_out ? "Stopped" : "STOP Messages"}
                </button>
              </div>
            </div>

            <div className="chat-messages">
              {conv.messages.map((m) => (
                <div key={m.id} className={`msg msg-${m.sender}`}>
                  <div>{m.text}</div>
                  <div className="msg-meta">
                    {m.sender.toUpperCase()} {m.intent ? `• ${m.intent}` : ""}
                  </div>
                </div>
              ))}
              {conv.opted_out && (
                <div className="msg msg-ops" style={{ alignSelf: "center" }}>
                  Opt-out active (STOP). All future outbound messages are suppressed.
                </div>
              )}
              {conv.human_takeover && !conv.opted_out && (
                <div className="msg msg-ops" style={{ alignSelf: "center" }}>
                  An operations specialist has taken over this chat.
                </div>
              )}
            </div>

            <form className="chat-input" onSubmit={onSubmit}>
              <input
                placeholder={
                  conv.opted_out
                    ? "You have opted out (STOP). Messaging is disabled."
                    : "Type your reply in English, Hindi, Hinglish, or Tamil..."
                }
                value={text}
                onChange={(e) => setText(e.target.value)}
                disabled={loading || conv.opted_out}
              />
              <button className="btn" type="submit" disabled={loading || conv.opted_out || !text.trim()}>
                Send
              </button>
            </form>
          </div>

          <div className="card">
            <div style={{ fontSize: 12, color: "var(--muted)", marginBottom: 6 }}>
              Quick test replies:
            </div>
            <div className="chip-row">
              {SAMPLE_PROMPTS.map((p) => (
                <button key={p} className="chip" onClick={() => sendMessage(p)} disabled={loading}>
                  {p}
                </button>
              ))}
            </div>
          </div>
        </>
      )}
    </div>
  );
}
