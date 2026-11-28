# Mock banking frontend changes

The team demo builds ti&m’s React frontend from [`starter/banking-frontend`](../../starter/banking-frontend) and layers these files onto the build using the [Compose overlay](../compose.trustroom.yml). Run `bash src/start-demo.sh` from the repository root to build and launch the integrated frontend.

| File | Change to the mock frontend |
| --- | --- |
| [`layout/Header.tsx`](layout/Header.tsx) | Replaces the two placeholder header actions with working buttons. The notification count comes from the signed-in customer’s unread reminders. The first check runs when the authenticated header mounts. |
| [`layout/ReminderInbox.tsx`](layout/ReminderInbox.tsx) and [`layout/ReminderInbox.module.css`](layout/ReminderInbox.module.css) | Adds a shared dialog using the bank’s existing controls. **Messages** shows saved reminders and proactive suggestions. **Notifications** shows the unread items that are due. Customers can add or remove a reminder, mark an item as read, dismiss a suggestion, or save it as a dated reminder. Suggestions link to supporting bookings in bank movements. |
| [`nginx.conf`](nginx.conf) and [`Dockerfile`](Dockerfile) | Packages the overlay and proxies `/api/reminders` from the mock frontend to the TrustRoom service on the Compose network. The browser sends the existing bank bearer token to this same-origin endpoint. |

The [inbox API](../trustroom/web/reminders.py) validates the bank session and reads the reference date from the banking API. The [recurrence detector](../trustroom/banking/reminders.py) checks recent bookings and scheduled debits. It looks for repeated incoming payments and bank transfers, as well as monthly, quarterly or yearly external debits. Its conservative rules require consecutive observations and exclude own transfers and already scheduled outgoing payments. Historical debit dates are estimates. The [separate Apertus call](../trustroom/assistant/reminders.py) ranks up to eight candidates using anonymous numbers, recurrence features and timing relative to the expected window. Code validates the returned selection and renders the message from known facts. A local ranking provides a fallback if the model fails.

The header refreshes once a minute while visible. The backend recomputes suggestions from current bookings and caches successful rankings of identical feature lists in memory. SQLite stores customer-entered reminders and read or dismissed state. Delivery is in e-banking when the customer is signed in. The bank fixture supplies the demo clock, so future reminders only become due when that clock advances.

For a synthetic demo, sign in as Daniela. The historical child-support credit appears as a suggested check, with supporting past bookings. Her November salary was already booked and the inbox can be opened from the header before starting a chat. [Persona](../../starter/resources/Demodaten/Personas/Persona_3_Daniela_Ruegg.md) · [Workshop notes](../../docs/WORKSHOP.md)
