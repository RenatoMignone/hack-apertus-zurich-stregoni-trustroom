import { useEffect, useRef, useState } from "react";
import { Link, useLocation } from "react-router";
import { useLogout } from "../api/auth";
import { Icon, type IconName } from "../components/Icon";
import { Modal } from "../components/Modal";
import { matchPage, pagePath } from "../routes";
import { useTrustRoom } from "../trustroom/TrustRoomProvider";
import styles from "./Header.module.css";
import { InboxContent, useReminderInbox, type InboxView } from "./ReminderInbox";
import inboxStyles from "./ReminderInbox.module.css";

export function Header() {
  const { panelOpen, setPanelOpen } = useTrustRoom();
  const logout = useLogout();
  const inbox = useReminderInbox();
  const [inboxView, setInboxView] = useState<InboxView | null>(null);
  const notificationMenu = useRef<HTMLDivElement>(null);
  const notificationsOpen = inboxView === "notifications";
  useEffect(() => {
    if (!notificationsOpen) return;
    const onOutside = (event: PointerEvent) => {
      if (event.target instanceof Node && !notificationMenu.current?.contains(event.target)) setInboxView(null);
    };
    const onEscape = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        setInboxView(null);
        notificationMenu.current?.querySelector("button")?.focus();
      }
    };
    document.addEventListener("pointerdown", onOutside);
    document.addEventListener("keydown", onEscape);
    return () => {
      document.removeEventListener("pointerdown", onOutside);
      document.removeEventListener("keydown", onEscape);
    };
  }, [notificationsOpen]);
  // On /trustroom the page already shows the TrustRoom, so the panel toggle is disabled there.
  const onTrustRoomPage = matchPage(useLocation().pathname)?.page.id === "trustroom";
  return (
    <header className={notificationsOpen ? `${styles.header} ${inboxStyles.openHeader}` : styles.header}>
      {/* Search is a dummy: it looks like the real e-banking but does nothing. */}
      <label className={styles.search}>
        <input placeholder="Search" aria-label="Search" />
        <Icon name="search" />
      </label>
      <div className={styles.actions}>
        <HeaderAction
          icon="trustroom"
          label="TrustRoom"
          active={panelOpen && !onTrustRoomPage}
          disabled={onTrustRoomPage}
          onClick={() => setPanelOpen(!panelOpen)}
        />
        <HeaderAction icon="mail" label="Messages" onClick={() => setInboxView("messages")} />
        <div className={inboxStyles.anchor} ref={notificationMenu}>
          <HeaderAction icon="bell" label="Notifications" badge={inbox.data?.unread || undefined}
            active={notificationsOpen} onClick={() => setInboxView(notificationsOpen ? null : "notifications")}
            controls="bank-notifications" />
          {notificationsOpen && (
            <section id="bank-notifications" className={inboxStyles.dropdown} aria-labelledby="bank-notifications-title">
              <h2 id="bank-notifications-title">Notifications</h2>
              <InboxContent view="notifications" inbox={inbox} onClose={() => setInboxView(null)} />
              <button type="button" className={inboxStyles.openMessages} onClick={() => setInboxView("messages")}>
                Open Messages
              </button>
            </section>
          )}
        </div>
        <Link to={pagePath("settings")} className={styles.action}>
          <Icon name="settings" size={24} />
          <span>Settings</span>
        </Link>
        <HeaderAction
          icon="logout"
          label="Log out"
          danger
          onClick={() => {
            // Close the TrustRoom too, so the next customer doesn't land in an open panel.
            setPanelOpen(false);
            void logout();
          }}
        />
      </div>
      {inboxView === "messages" && (
        <Modal title="Messages" open width={620} onClose={() => setInboxView(null)}>
          <InboxContent view="messages" inbox={inbox} onClose={() => setInboxView(null)} />
        </Modal>
      )}
    </header>
  );
}

interface ActionProps {
  icon: IconName;
  label: string;
  onClick?: () => void;
  active?: boolean;
  disabled?: boolean;
  badge?: number;
  danger?: boolean;
  controls?: string;
}

function HeaderAction({ icon, label, onClick, active, disabled, badge, danger, controls }: ActionProps) {
  return (
    <button
      type="button"
      className={`${styles.action} ${active ? styles.active : ""} ${danger ? styles.danger : ""}`}
      onClick={onClick}
      disabled={disabled}
      aria-pressed={controls ? undefined : active}
      aria-expanded={controls ? active : undefined}
      aria-controls={controls && active ? controls : undefined}
    >
      <Icon name={icon} size={24} />
      <span>{label}</span>
      {badge !== undefined && <span className={styles.badge}>{badge}</span>}
    </button>
  );
}
