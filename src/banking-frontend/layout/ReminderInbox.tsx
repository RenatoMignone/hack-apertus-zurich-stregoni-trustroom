import { useState, type FormEvent } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link } from "react-router";
import { getAuth } from "../auth";
import { Button } from "../components/Button";
import styles from "./ReminderInbox.module.css";

type Reminder = {
  id: string;
  source: "manual" | "suggested" | "payment";
  title: string;
  text?: string;
  due_date?: string;
  booking_ids?: string[];
  payment_status?: "pending" | "completed";
  due: boolean;
  read: boolean;
};

type Inbox = {
  today: string;
  items: Reminder[];
  unread: number;
  suggestions_available: boolean;
  payment_notices_available: boolean;
};
export type InboxView = "messages" | "notifications";
const endpoint = "/api/reminders";

async function request(path: string, init: RequestInit = {}) {
  const auth = getAuth();
  if (!auth) throw new Error("Sign in to access reminders.");
  const headers = new Headers(init.headers);
  headers.set("Authorization", `Bearer ${auth.token}`);
  if (init.body) headers.set("Content-Type", "application/json");
  const result = await fetch(endpoint + path, { ...init, headers, cache: "no-store" });
  if (!result.ok) {
    const error = await result.json().catch(() => null);
    throw new Error(typeof error?.detail === "string" ? error.detail : "Reminders are temporarily unavailable.");
  }
  return result;
}

export function useReminderInbox() {
  const auth = getAuth();
  return useQuery({
    queryKey: ["trustroom-reminders", auth?.customer_id],
    queryFn: async ({ signal }): Promise<Inbox> => (await request("", { signal })).json(),
    enabled: Boolean(auth),
    refetchInterval: 60_000,
    staleTime: 15_000,
    retry: false,
  });
}

type Change = { reminder: string; action: "read" | "dismiss" } | { title: string; due_date: string };

export function InboxContent({ view, inbox, onClose }: {
  view: InboxView;
  inbox: ReturnType<typeof useReminderInbox>;
  onClose: () => void;
}) {
  const queryClient = useQueryClient();
  const customerId = getAuth()?.customer_id;
  const [draft, setDraft] = useState<{ title: string; dueDate: string } | null>(null);
  const { data } = inbox;
  const notifications = view === "notifications";
  const items = (data?.items ?? []).filter((item) => !notifications || (item.due && !item.read));
  const update = useMutation({
    mutationFn: async (change: Change) => {
      if ("reminder" in change) {
        await request(`/${encodeURIComponent(change.reminder)}`, {
          method: "PATCH", body: JSON.stringify({ action: change.action }),
        });
      } else {
        await request("", { method: "POST", body: JSON.stringify(change) });
      }
    },
    onSuccess: async (_result, change) => {
      if ("title" in change) setDraft(null);
      await queryClient.invalidateQueries({ queryKey: ["trustroom-reminders", customerId] });
    },
  });

  function startDraft(title = "") {
    if (!data) return;
    update.reset();
    setDraft({ title, dueDate: data.today });
  }

  function saveReminder(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (draft?.title.trim()) update.mutate({ title: draft.title.trim(), due_date: draft.dueDate });
  }

  return (
    <div className={styles.inbox}>
      {view === "messages" && data && !draft && (
        <div><Button variant="secondary" onClick={() => startDraft()}>Add reminder</Button></div>
      )}
      {draft && data && (
        <form className={styles.form} onSubmit={saveReminder}>
          <label>Reminder<input value={draft.title} onChange={(e) => setDraft({ ...draft, title: e.target.value })}
            maxLength={140} required /></label>
          <label>Date<input type="date" min={data.today} value={draft.dueDate}
            onChange={(e) => setDraft({ ...draft, dueDate: e.target.value })} required /></label>
          <div className={styles.actions}>
            <Button type="submit" disabled={update.isPending}>Save reminder</Button>
            <Button variant="link" disabled={update.isPending} onClick={() => setDraft(null)}>Cancel</Button>
          </div>
        </form>
      )}
      {inbox.isPending && <p role="status">Checking reminders…</p>}
      {inbox.isError && <p role="alert">{inbox.error.message} <Button variant="link" onClick={() => void inbox.refetch()}>Retry</Button></p>}
      {data?.suggestions_available === false && <p role="status">Suggested checks are temporarily unavailable.</p>}
      {data?.payment_notices_available === false && <p role="status">Payment notices are temporarily unavailable.</p>}
      {update.isError && <p role="alert">{update.error.message}</p>}
      {data && !items.length && <p>{notifications ? "You have no unread notifications." : "You have no messages yet."}</p>}
      {items.map((item) => (
        <article className={styles.item} key={item.id}>
          <div className={styles.meta}>
            {item.source === "suggested" ? "Suggested check" : item.source === "payment" ? "Payment notice" : "Your reminder"}
            {item.due_date && <> · <time dateTime={item.due_date}>{item.due_date}</time></>}
            {item.due && !item.read && <strong> · New</strong>}
          </div>
          <h3>{item.title}</h3>
          {item.text && <p>{item.text}</p>}
          <div className={styles.actions}>
            {item.booking_ids?.length ? <Link onClick={onClose}
              to={`/movements?${new URLSearchParams({ ids: item.booking_ids.join(",") })}`}>Show transactions</Link> : null}
            {item.payment_status && <Link onClick={onClose} to={`/payments?tab=${item.payment_status}`}>Open payments</Link>}
            {item.due && !item.read && <Button variant="link" disabled={update.isPending}
              onClick={() => update.mutate({ reminder: item.id, action: "read" })}>Mark as read</Button>}
            {item.source === "suggested" && <Button variant="link" disabled={update.isPending || Boolean(draft)}
              onClick={() => startDraft(item.title.slice(0, 140))}>Save as reminder</Button>}
            <Button variant="link" disabled={update.isPending}
              onClick={() => update.mutate({ reminder: item.id, action: "dismiss" })}>
              {item.source === "manual" ? "Remove" : "Dismiss"}
            </Button>
          </div>
        </article>
      ))}
    </div>
  );
}
