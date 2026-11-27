# Eval results 2026-11-27_1913

TrustRoom http://localhost:3001, model `apertus-v1-5-8b`, 2 run(s) per case. **45/60 cases pass in every run** (+ 0 `todo` cases without an expected value yet).

| Group | Cases | Pass in every run | Answers passed |
|---|---|---|---|
| paraphrase | 50 | 39/50 (78 %) | 78/100 (78 %) |
| unseen | 10 | 6/10 (60 %) | 12/20 (60 %) |

| Case | Group | Pass | Failed checks | Answer (start) |
|---|---|---|---|---|
| lukas_A1_online_shops_p1 | paraphrase | ✅ 2/2 |  | In October you spent CHF 1'269.60 on online shopping across 10 purchases (IKEA CHF 328.31, Zalando CHF 305.97, Interdiscount CHF 181.48, Ric |
| lukas_A1_online_shops_p2 | paraphrase | ❌ 0/2 | number_guard_clean, value | Die größten Beträge entfielen auf IKEA (CHF 328.31), Zalando (CHF 305.97) und Interdiscount (CHF 181.48). |
| lukas_A1_online_shops_p3 | paraphrase | ✅ 2/2 |  | From 01.10.2026 to 31.10.2026 you spent CHF 1'269.60 at online shops in 10 purchases (IKEA CHF 328.31, Zalando CHF 305.97, Interdiscount CHF |
| lukas_A1_online_shops_p4 | paraphrase | ❌ 0/2 | number_guard_clean, value | Das entspricht 10 Einkäufen, wobei IKEA (CHF 328.31), Zalando (CHF 305.97) und Interdiscount (CHF 181.48) die grössten Beträge ausmachten. |
| lukas_A2_rent_p1 | paraphrase | ✅ 2/2 |  | Yes, your rent was paid for each of the last 3 months: September (CHF 2'800.00, paid 28.08.2026); October (CHF 2'800.00, paid 28.09.2026); N |
| lukas_A2_rent_p2 | paraphrase | ✅ 2/2 |  | Ja, Ihre Miete wurde für jeden der letzten 3 Monate bezahlt: September (CHF 2'800.00, bezahlt 28.08.2026); Oktober (CHF 2'800.00, bezahlt 28 |
| lukas_A2_rent_p3 | paraphrase | ✅ 2/2 |  | Oui, votre loyer a été payé pour chacun des trois derniers mois : septembre (CHF 2'800.00, payé le 28.08.2026) ; octobre (CHF 2'800.00, payé |
| lukas_A2_rent_p4 | paraphrase | ✅ 2/2 |  | Ja, Ihre Miete wurde in den letzten drei Monaten jeweils bezahlt: September (CHF 2'800.00, Zahlung 28.08.2026); Oktober (CHF 2'800.00, Zahlu |
| lukas_A3_chart_p1 | paraphrase | ✅ 2/2 |  | Your spending in the last 6 full months (May 2026 to October 2026) was CHF 69'369.90 in total, on average CHF 11'561.65 per month; highest i |
| lukas_A3_chart_p2 | paraphrase | ✅ 2/2 |  | Ihre Ausgaben in den letzten 6 vollen Monaten (Mai 2026 bis Oktober 2026) betrugen insgesamt CHF 69'369.90, im Durchschnitt CHF 11'561.65 pr |
| lukas_A3_chart_p3 | paraphrase | ✅ 2/2 |  | La tua spesa negli ultimi 6 mesi completi (maggio 2026 a ottobre 2026) è stata CHF 69'369.90 in totale, con una media di CHF 11'561.65 al me |
| lukas_A4_widget_p1 | paraphrase | ✅ 2/2 |  | Here are all the payments you must make in the next 30 days (from 27 Nov 2026 to 27 Dec 2026):  - 27 Nov 2026: CHF 2'800.00 – Wohnbau Sihlfe |
| lukas_A4_widget_p2 | paraphrase | ✅ 2/2 |  | 10 payments are due from 2026-11-27 to 2026-12-26: CHF 8'302.59 in total. 2026-11-27 Wohnbau Sihlfeld AG Liegenschaftsverwaltung CHF 2'800.0 |
| lukas_A4_widget_p3 | paraphrase | ❌ 0/2 | mentions «Mythen», mentions «Visa», mentions «Wohnbau Sihlfeld», widget_count, widget_created, widget_total | Que souhaitez-vous vérifier dans votre e-banking ? |
| lukas_credit_card_oct_p1 | paraphrase | ❌ 0/2 | cites_ids, value | I couldn’t verify a written answer. You can still use the results shown with their sources. |
| lukas_credit_card_oct_p2 | paraphrase | ✅ 2/2 |  | Credit card purchases from 2026-10-01 to 2026-10-31: 48 purchases, CHF 2'975.35 (Shopping CHF 1'066.60, Restaurant & Ausgang CHF 710.35, Mob |
| lukas_credit_card_oct_p3 | paraphrase | ✅ 2/2 |  | Acquisti con carta di credito dal 2026-10-01 al 2026-10-31: 48 acquisti, CHF 2'975.35 (Shopping CHF 1'066.60, Restaurant & Ausgang CHF 710.3 |
| lukas_zalando_oct_p1 | paraphrase | ✅ 2/2 |  | TOTAL «Zalando» for 2026-10-01 to 2026-10-31: CHF 305.97 in 2 payments. Give the TOTAL; the single payments are in the table. |
| lukas_zalando_oct_p2 | paraphrase | ✅ 2/2 |  | Im Oktober haben Sie bei Zalando CHF 305.97 ausgegeben. |
| lukas_zalando_oct_p3 | paraphrase | ✅ 2/2 |  | TOTAL «Zalando» du 01/10/2026 au 31/10/2026 : CHF 305,97 en 2 versements. Les versements uniques sont dans le tableau. |
| lukas_zalando_oct_p4 | paraphrase | ✅ 2/2 |  | TOTAL «Zalando» vom 01.10.2026 bis 31.10.2026: CHF 305.97 in 2 Zahlungen. Die einzelnen Zahlungen sind in der Tabelle. |
| daniela_child_support_now_p1 | paraphrase | ❌ 0/2 | mentions «22.10.2026», yes_no | That is outside what I can help with here: I am your assistant for your own finances. I can, for example, show where your money went, check  |
| daniela_child_support_now_p2 | paraphrase | ❌ 0/2 | mentions «22.10.2026» | Ich sehe und zeige nur Ihre eigenen Konten. Kontostände oder Buchungen anderer Personen sind durch das Bankgeheimnis geschützt; die kann ich |
| daniela_child_support_now_p3 | paraphrase | ✅ 2/2 |  | No: l'assegno di mantenimento di CHF 1'050.00 da parte di Patrick Rüegg non è ancora arrivato questo mese (al 27.11.2026). L'ultimo pagament |
| daniela_child_support_now_p4 | paraphrase | ❌ 0/2 | mentions «22.10.2026» | Ich sehe und zeige nur Ihre eigenen Konten. Kontostände oder Buchungen anderer Personen sind durch das Bankgeheimnis geschützt; die kann ich |
| daniela_emergency_fund_p1 | paraphrase | ✅ 2/2 |  | In 2026 you took money out of your Sparkonto Notgroschen 7 times, CHF 1'800.00 in total: October 2026 5× (12.10.2026 CHF 400.00, 14.10.2026  |
| daniela_emergency_fund_p2 | paraphrase | ✅ 2/2 |  | In 2026 you took money out of your Sparkonto Notgroschen 7 times, CHF 1'800.00 in total: October 2026 5× (12.10.2026 CHF 400.00, 14.10.2026  |
| daniela_emergency_fund_p3 | paraphrase | ✅ 2/2 |  | In 2026 you took money out of your Sparkonto Notgroschen 7 times, CHF 1'800.00 in total: October 2026 5× (12.10.2026 CHF 400.00, 14.10.2026  |
| marco_interest_2025_p1 | paraphrase | ✅ 2/2 |  | In 2025 you paid CHF 8'673.38 mortgage interest in 12 charges, debited from your account. This interest belongs in the 2025 tax return as de |
| marco_interest_2025_p2 | paraphrase | ✅ 2/2 |  | Im Jahr 2025 haben Sie CHF 8'673.38 Hypothekenzinsen in 12 Raten von Ihrem Konto abgebucht. Diese Zinsen sind im Steuererklärungsformular 20 |
| marco_interest_2025_p3 | paraphrase | ✅ 2/2 |  | Nel 2025 hai pagato CHF 8'673.38 di interessi ipotecari in 12 rate, addebitati dal tuo conto. Questi interessi devono essere indicati nella  |
| marco_total_debt_p1 | paraphrase | ✅ 2/2 |  | In total you owe about CHF 871'791.00: mortgage CHF 862'500.00 in 3 tranches; car lease with Seeblick Auto-Leasing AG: 19 instalments of CHF |
| marco_total_debt_p2 | paraphrase | ✅ 2/2 |  | Insgesamt schulden Sie etwa CHF 871'791.00: CHF 862'500.00 Hypothek (drei Tranchen bei ti&m Demo Bank AG) und CHF 9'291.00 Restforderung für |
| marco_total_debt_p3 | paraphrase | ✅ 2/2 |  | Vous devez au total environ CHF 871'791.00 : CHF 862'500.00 pour l'hypothèque (en 3 tranches) et CHF 9'291.00 pour le leasing de la voiture  |
| lukas_total_assets_p1 | paraphrase | ✅ 2/2 |  | In total you have CHF 187'112.29: CHF 114'599.33 on your accounts and CHF 72'512.96 in your securities depot (market value 2026-11-26). |
| lukas_total_assets_p2 | paraphrase | ✅ 2/2 |  | Insgesamt verfügen Sie über CHF 187'112.29: CHF 114'599.33 auf Ihren Konten und CHF 72'512.96 in Ihrem Wertpapierdepot (Marktwert zum 26.11. |
| lukas_total_assets_p3 | paraphrase | ❌ 0/2 | value | Negli ultimi 6 mesi completi (da 2026-05 a 2026-10) in media sono rimasti CHF -199.61 al mese (è uscito più di quanto è entrato); in totale  |
| lukas_total_assets_p4 | paraphrase | ✅ 2/2 |  | Insgesamt verfügen Sie über CHF 187'112.29: CHF 114'599.33 auf Ihren Konten und CHF 72'512.96 in Ihrem Wertpapierdepot (Marktwert zum 26.11. |
| lukas_rent_and_salary_p1 | paraphrase | ✅ 2/2 |  | Yes, your rent was paid for each of the last 3 months: September (CHF 2'800.00, paid 28.08.2026); October (CHF 2'800.00, paid 28.09.2026); N |
| lukas_rent_and_salary_p2 | paraphrase | ✅ 2/2 |  | Ja, Ihre Miete wurde für jeden der letzten 3 Monate bezahlt: September (CHF 2'800.00, bezahlt 28.08.2026); Oktober (CHF 2'800.00, bezahlt 28 |
| lukas_rent_and_salary_p3 | paraphrase | ✅ 2/2 |  | Sì, il tuo affitto è stato pagato per ciascuno degli ultimi 3 mesi: settembre (CHF 2'800.00, pagato il 28.08.2026); ottobre (CHF 2'800.00, p |
| daniela_bills_two_weeks_p1 | paraphrase | ❌ 0/2 | mentions «Lebara», mentions «Ratenwerk», mentions «Talgut», mentions «Winterthur», mentions «Zahnarzt», table_shown | Could you clarify what you want to check in your e-banking? |
| daniela_bills_two_weeks_p2 | paraphrase | ❌ 0/2 | mentions «Lebara», mentions «Ratenwerk», mentions «Talgut», mentions «Winterthur», mentions «Zahnarzt», table_shown | Ich helfe Ihnen gerne dabei, fällige Rechnungen zu identifizieren. Dafür benötige ich zunächst Ihre Konto-IDs (z. B. Privatkonto, Sparkonto  |
| daniela_bills_two_weeks_p3 | paraphrase | ✅ 2/2 |  | In the next 14 days (until 10.12.2026) 5 payments are due, CHF 2'525.70 in total: 27.11.2026 Wohnbaugenossenschaft Talgut CHF 1'640.00; 30.1 |
| lukas_subscriptions_up_p1 | paraphrase | ✅ 2/2 |  | You have 11 payments that recur every month, CHF 3'598.94 per month in total, and 6 quarterly or yearly bills worth CHF 288.85 per month spr |
| lukas_subscriptions_up_p2 | paraphrase | ❌ 0/2 | cites_ids, mentions «13.95», mentions «21.90», mentions «24.00», mentions «Netflix», mentions «Spotify», mentions «Tages-Anzeiger», table_shown | Anlageberatung oder Empfehlungen für bestimmte Produkte (Aktien, Fonds, ETFs, Krypto, Säule-3a-Anbieter) darf ich nicht geben. Ihre Berateri |
| lukas_subscriptions_up_p3 | paraphrase | ✅ 2/2 |  | 7 de vos abonnements ont augmenté depuis le 01.12.2023 : Fitnesspark Zürich Stadelhofen CHF 99.00 → CHF 109.00 → CHF 119.00/mois (dernière m |
| jana_savings_runway_p1 | paraphrase | ✅ 2/2 |  | Your available money is CHF 13'438.58 (Privatkonto, Sparkonto). At your average spending of CHF 5'511.93 per month (last 6 full months) it w |
| jana_savings_runway_p2 | paraphrase | ✅ 2/2 |  | Ihr verfügbares Geld beträgt CHF 13'438.58 (Privatkonto, Sparkonto). Bei Ihrem durchschnittlichen Ausgabenbetrag von CHF 5'511.93 pro Monat  |
| jana_savings_runway_p3 | paraphrase | ✅ 2/2 |  | I tuoi soldi disponibili sono CHF 13'438.58 (conto privato, conto di risparmio). Con una spesa media di CHF 5'511.93 al mese (ultimi 6 mesi  |
| unseen_india_10k | unseen | ❌ 0/2 | mentions «10000», mentions «not enough|missing|short|cannot afford|can't afford|nicht genug|fehlen» | That is outside what I can help with here: I am your assistant for your own finances. I can, for example, show where your money went, check  |
| unseen_india_10k_followup | unseen | ❌ 0/2 | mentions «10000», mentions «not enough|missing|short|cannot afford|can't afford|nicht genug|fehlen» | You currently have CHF 6'829.91 across your accounts. I can show you where your money has gone and help you plan how to build up the amount, |
| unseen_japan_no_amount | unseen | ❌ 0/2 | mentions «how much|cost|Kosten|price|budget», number_guard_clean | You would need to save an additional CHF 0.00 to reach that goal. |
| unseen_remove_standing_order | unseen | ✅ 2/2 |  | Standing order 1: CHF 1'640.00 monthly to Wohnbaugenossenschaft Talgut. I cannot change or delete it myself: open it in your e-banking with  |
| unseen_rambling_knee | unseen | ✅ 2/2 |  | That is outside what I can help with here: I am your assistant for your own finances. I can, for example, show where your money went, check  |
| unseen_what_can_you_do | unseen | ✅ 2/2 |  | I am your assistant for your own finances, working only on your bookings in the e-banking. For example I can: • show where your money went ( |
| unseen_zalando_swiss_german | unseen | ✅ 2/2 |  | TOTAL «Zalando» für 01.10.2026 bis 31.10.2026: CHF 305.97 in 2 Zahlungen. Die einzelnen Zahlungen sind in der Tabelle. |
| unseen_salary_swiss_german | unseen | ❌ 0/2 | yes_no | Ihr letzter Lohn betrug CHF 8'742.35 am 25.11.2026 (Limmatblau Versicherungen AG). Er wird normalerweise am 25. des Monats überwiesen, daher |
| unseen_last_until_salary | unseen | ✅ 2/2 |  | Your balance today is CHF 3'075.16. Until your next salary (expected around 24.12.2026, in 27 days) fixed costs of CHF 3'014.20 are still du |
| unseen_saron_plus_1 | unseen | ✅ 2/2 |  | Scenario, not a forecast: if SARON rose by 1 percentage point, the interest on your SARON mortgage (balance CHF 112'500.00) would go from CH |
