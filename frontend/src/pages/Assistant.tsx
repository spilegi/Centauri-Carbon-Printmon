import { useEffect, useRef, useState } from 'react';
import type { FormEvent } from 'react';
import { api, ApiError } from '../api';
import { Badge } from '../components/Badge';
import { Button } from '../components/Button';
import { Card } from '../components/Card';
import { EmptyState } from '../components/EmptyState';
import { useToast } from '../toast';

interface ChatMessage {
  role: 'user' | 'assistant';
  text: string;
  contextUsed?: string[];
}

export function AssistantPage() {
  const toast = useToast();
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [input, setInput] = useState('');
  const [conversationId, setConversationId] = useState<string | undefined>(undefined);
  const [busy, setBusy] = useState(false);
  const listRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    listRef.current?.scrollTo({ top: listRef.current.scrollHeight });
  }, [messages, busy]);

  const send = async (e: FormEvent) => {
    e.preventDefault();
    const message = input.trim();
    if (!message || busy) return;
    setInput('');
    setMessages((m) => [...m, { role: 'user', text: message }]);
    setBusy(true);
    try {
      const res = await api.chat({ message, ...(conversationId ? { conversationId } : {}) });
      setConversationId(res.conversationId);
      setMessages((m) => [...m, { role: 'assistant', text: res.reply, contextUsed: res.contextUsed }]);
    } catch (err) {
      toast.error(err instanceof ApiError ? err.message : 'Chat request failed');
      setMessages((m) => [...m, { role: 'assistant', text: '⚠ Request failed — see the error above.' }]);
    } finally {
      setBusy(false);
    }
  };

  const reset = () => {
    setMessages([]);
    setConversationId(undefined);
    setInput('');
  };

  return (
    <div className="page page-chat">
      <div className="page-header">
        <h1>Assistant</h1>
        {messages.length > 0 && (
          <Button size="sm" onClick={reset} title="Start a new conversation">
            New conversation
          </Button>
        )}
      </div>

      <Card className="chat-card">
        <div className="chat-messages" ref={listRef} aria-live="polite">
          {messages.length === 0 && !busy ? (
            <EmptyState
              title="Ask about your printers"
              hint="The assistant can read telemetry, camera frames, failure history and job stats to help you troubleshoot. It is read-only — it never changes settings."
            />
          ) : (
            messages.map((m, i) => (
              <div key={i} className={`chat-msg chat-msg-${m.role}`}>
                <div className="chat-msg-role small muted">{m.role === 'user' ? 'You' : 'Assistant'}</div>
                <div className="chat-msg-body">{m.text}</div>
                {m.contextUsed && m.contextUsed.length > 0 && (
                  <div className="chip-row">
                    {m.contextUsed.map((c) => (
                      <Badge key={c} tone="info" title="Context used from your system">
                        {c}
                      </Badge>
                    ))}
                  </div>
                )}
              </div>
            ))
          )}
          {busy && (
            <div className="chat-msg chat-msg-assistant">
              <div className="chat-msg-role small muted">Assistant</div>
              <div className="chat-msg-body">
                <span className="spinner spinner-sm" aria-label="Assistant is typing" /> Thinking…
              </div>
            </div>
          )}
        </div>
        <form className="chat-input-row" onSubmit={send}>
          <input
            value={input}
            onChange={(e) => setInput(e.target.value)}
            placeholder="e.g. Why did layer 12 look wrong on my printer?"
            aria-label="Message"
            disabled={busy}
          />
          <Button variant="primary" type="submit" loading={busy} disabled={!input.trim()} title="Send message">
            Send
          </Button>
        </form>
      </Card>
    </div>
  );
}
