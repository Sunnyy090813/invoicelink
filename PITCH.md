# InvoiceLink: 5-minute founder pitch (script)

Speak naturally. Learn the points, don't read word for word. Times are targets.

---

## 1. Who I am (45 sec)

Hi, I'm Umesh Chandra, founder of InvoiceLink. I'm a final-year B.Tech Computer
Science student at SRM University-AP, specialising in cloud computing.

I like finding a slow, annoying task and building something that removes it.
My first build was a Python bot that pulled Instagram data through APIs and
replaced the manual tracking my friends were doing by hand. They used it.
I've also built a full-stack dashboard with Node.js and MySQL, and deployed apps on AWS.

## 2. My best work (30 sec)

In my undergraduate research, our team of three built a new memory-management
policy for AI workloads in C++ and Python. We tested 10 different approaches on
72 real AI workloads, and ours was the best: it cut memory traffic by 6.2%.
We're now writing a conference paper on it.

## 3. Why InvoiceLink will win (1 min)

**Who it's for:** freelancers and small businesses in India: designers,
developers, tutors, consultants, small agencies.

**The problem:** they hate making invoices. They copy an old Word file, change
numbers by hand, make GST mistakes, send a PDF, and then have no idea if the client
even opened it. Chasing payments is awkward and slow.

**Why not just use Claude?** Claude can *write* an invoice, but the moment the chat
ends, that invoice is just text. It can't:
- give the client a live link that stays up,
- show the payment details and a UPI button,
- tell you when the client opened it,
- track what's paid, unpaid and overdue across all your clients,
- let you fix a number and have the client's link update instantly.

InvoiceLink does all of that. Claude does the writing; my app does the business.

## 4. Demo (2 min)

*(Have the app open and logged in, and Claude open with the connector turned on.)*

1. In Claude, type:
   *"Create an invoice for Acme Pvt Ltd for 3 days of brand design at ₹8,000 a day
   and a logo pack for ₹5,000. Add 18% GST, due in 7 days."*
2. Show Claude calling **create_invoice**, and the reply with the client link: ₹34,220.
3. Switch to the app and refresh. INV-1001 is in the list.
4. Open it and **edit**: change 3 days to 4. The total updates live to ₹43,660. Save.
5. Open **"See what the client sees"**: a clean invoice page with a UPI pay button.
   Open it on your phone too, to show it works on mobile.
6. Back in the list: **client views** went up, and the status changed to *sent*
   automatically when the client opened it.
7. In Claude: *"Mark INV-1001 as paid"*. Refresh: the status is now **paid**.
8. Bonus: *"Show me my unpaid invoices"*. Claude lists them with totals.

Say while demoing: "Notice there's no AI in my app. Claude did the writing on my
own Claude plan. My app just stored it, kept it live, and tracked it."

## 5. The money (45 sec)

**Cost to run:** No AI bills. Only hosting and a database. A small paid server
and database cost roughly ₹1,500 a month and can serve hundreds of customers, which
works out to only a few rupees per customer per month.

**What I'll charge:** Free for up to 5 invoices a month, so people can try it. Pro is ₹199 a month
for unlimited invoices, payment reminders and your own logo.

**First 100 customers:**
- Freelancers I already know at college and in design and dev communities on LinkedIn and Instagram.
- Every invoice says "Sent with InvoiceLink", so each invoice is an ad shown to
  a business that pays freelancers.
- Partnering with a few CAs (chartered accountants) who already help freelancers with GST.

**After 1 year:** about 1,000 users, with 200 paying (around ₹40,000 a month). That's my target.

**After 3 years:** built-in payments (collect UPI and cards and take a small
fee per payment), automatic GST e-invoicing, and automatic reminders. Then I'd move up from
freelancers to small agencies and businesses, the same customers who later need
spend-management tools like Volopay's.

---

### Before recording, check:
- [ ] App opened once in the last 15 minutes (so it's awake)
- [ ] Logged in, with the connector turned on in a new Claude chat
- [ ] Delete old test invoices (Delete button at the bottom of each invoice) so the list is clean
- [ ] Total time under 5:00 (do one practice run with a timer)
- [ ] Video link shared as "Anyone with the link can view"
