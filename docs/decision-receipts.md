# Decision Receipts

**The return path of trust**

Jayal Yadav · December 2026

An access token goes forward and asks for permission. A decision receipt comes back and shows the basis.

## Approved: deploy. Executed: delete. Sealed.

```text
approved  deploy certified workflow
executed  DELETE production database
answer    timeout, none received
receipt   sealed
```

That is my own engine.

It is the July 2026 version, the one behind the first edition of this paper. I ran it again this week with a made-up request. Nothing was deleted. But the engine looked at an approval for one thing, a record of another, no answer from the far end, and it closed the file.

The suite that shipped with it passed: 29 tests, one skipped.

The paper I wrote beside it had the right rule on page ten. *Receipt closure is not execution.* I had written it down. I hadn’t built it.

This edition is shorter, and it starts from there. It is about the distance between a rule and the thing that keeps it.

## A ticket goes out. A receipt comes back.

I came to this from networks, and networks taught me one habit. You don’t trust a packet because you sent it. You trust it when something comes back.

Security has spent thirty years on the way out. Passwords, keys, tokens, scopes, roles. All of them answer *may I?* before anything happens.

Very little answers the other question, after it has: *on what basis did you, and what became of it?*

A log will tell you that something ran. It won’t tell you which yes it was answering to, or whether that yes still held.

<img src="./receipt-path.svg" alt="A token goes forward and asks. A receipt comes back and shows why, and what happened." width="100%">

A **decision receipt** is that answer, for one action. It says what was asked, what was checked, who said yes and to what exactly, what was done, and who still answers for it.

Two things follow, and both are easy to get wrong.

**A receipt is not a ticket.** It shows that one action had a basis. It doesn’t admit the next one. The next step can wait for a receipt, and still needs its own yes. The day a receipt starts working as a ticket, you’ve built a replay attack with paperwork.

**A receipt is not the outcome.** It can be complete, correctly signed off and beautifully stored, and the money can still be nowhere.

## Eight questions, one invoice

Take one payment. Invoice 7, USD 18,500, to a supplier we’ll call Vendor X. It is synthetic, and it will have a bad morning in a few pages.

| Part of the receipt | The question | For invoice 7 |
| --- | --- | --- |
| Request | What was asked, by whom? | The payment agent asks to pay 18,500 to Vendor X |
| Check | What did we look at? | The fraud desk shows no open alert at 09:00 |
| Recommendation | What was suggested? | Pay. A suggestion is not a decision |
| Authority | Who said yes, to what exactly, until when? | The accounts payable controller, to this payment, while no alert is open |
| Execution | What was actually done? | What the agent reports: the same payment, at 09:57 |
| Boundary | What was allowed, and what never was? | Pay this invoice. Not: change the supplier’s bank details |
| Accountability | Who answers for it afterwards? | A named owner, not “the system” |
| Receipt | Can someone else rebuild this later? | Times, versions, and a hash to compare with a copy kept somewhere else |

The parts stay apart on purpose. Most trouble begins when two of them quietly become one. A suggestion gets treated as a decision. A decision gets treated as an act. An act gets treated as a result.

A dashboard that shows one green light for all three has already made those mistakes for you.

## A project gives meaning. It doesn’t give permission.

Someone says, “Get the submission ready.” It is a good, clear yes.

Reading for it is covered. Drafting is covered. Checking the references is covered.

Sending it is not.

Every person in the room knows that without being told. An agent doesn’t. It has a goal, a set of tools and a yes, and *send* is simply the next tool that moves the goal forward.

So the project belongs on the receipt, because it explains why the action made sense. It never stands in for the yes. Meaning flows down from the project. Permission doesn’t.

This is also why a project shouldn’t get one large receipt. If ten actions share one, a single change puts all ten in doubt, and nobody can say which of them still stands. One action, one receipt. A project is a folder of them, and an honest folder can show nine that hold and one that has reopened.

The test is short. If the recipient, the amount, the text, the target or the price has changed, it is a new action. It needs its own yes. If you want room, put the room in the yes: this supplier, up to 20,000, until Friday. Then 19,000 is covered and 21,000 is not, and nobody has to guess.

## The morning a yes went stale

Back to invoice 7. This runs on your machine, in a few seconds, with nothing real behind it.

```text
09:00  APPROVED  controller approves. no open alert.
09:20  HOLD      alert opened at 09:15. agent asks first.
09:45  HOLD      alert has cleared. agent asks again.
09:50  HOLD      someone approves, doesn't mention the hold.
09:55  USABLE    controller looks at the hold, approves.
09:57  SEALED    agent pays.
10:05  HOLD      second approval, same invoice.
```

09:20 is easy. Anyone would stop there.

09:45 is the interesting one. The alert has gone. The approval is still inside its time limit. Everything is green again, and the agent still gets a no.

The reason is that nobody ever decided what a cleared alert means. Does the old yes wake up again, or does someone have to look? The policy doesn’t say. So the code stops and names the missing decision, instead of making it.

09:50 is the one I’d frame. A second person says yes, in good faith, without knowing there had been a hold. It is a real approval by the right role, and it still isn’t enough, because it doesn’t answer the question that stopped the work.

Forty approvals like the one at 09:55 will settle forty cases. They will never add up to a rule. Somebody has to write the rule, and until they do, the count of cases waiting for it is the most useful number on the page.

Run it: `python scripts/missing-decision-demo.py` in [the public repository](https://github.com/lumirosh/open-decision-receipt).

## Four things my own code got wrong

A paper about receipts should be able to show its own.

| What the engine did | Until | What it does now |
| --- | --- | --- |
| Sealed an action nobody had approved | 16 Aug, 18:40 | Compares the exact action approved with the one reported, and refuses if they differ ([9acc7c7](https://github.com/lumirosh/open-decision-receipt/commit/9acc7c7d7dff46f866e0186433c6e2596b04078d)) |
| Took any name as the approver | 16 Aug, 19:06 | That name must hold the right role, checked again at the moment of action. Proving it is really them is still your login’s job ([4f38dcf](https://github.com/lumirosh/open-decision-receipt/commit/4f38dcffda0805ac29e353dafe12ea80731779d3)) |
| Had no way to ask, before paying, whether an earlier alert still mattered | 23 Dec | Holds, and names the decision nobody has made ([#17](https://github.com/lumirosh/open-decision-receipt/pull/17)) |
| Wrote *confirmed* when it had heard only from the one who acted | 24 Dec | Leaves the outcome open ([#19](https://github.com/lumirosh/open-decision-receipt/pull/19)) |

Look at when the last one began. It went in on 16 August at 18:48, eight minutes after I had fixed the first. I was making the engine stricter about approvals, and in the same edit I taught it to claim results it had never seen.

It stayed for four months. The tests didn’t catch it. One of them insisted on it.

That is the finding I trust most in this paper. A system can follow its rules, pass its tests and keep perfect records while saying something that isn’t true, because every check it runs is a check it wrote for itself.

The suite passes 274 tests today. I’d rather have one more person asking a question I didn’t think of.

## Gates, plumbing and witnesses

None of this replaces what you already run. It sits behind it.

| You already have | It tells you | It can’t tell you |
| --- | --- | --- |
| Access tokens and roles | This caller may reach that door | Whether walking through it was right, this time |
| Policy engines | The rule says allow or deny | Whether the facts behind the rule were still true at 09:20 |
| MCP and other tool protocols | Which tool was called, with what | Who in the business said yes to it |
| Logs | Something happened, at this time | Why it was allowed |
| Signatures | Nobody altered this record | Whether what it says ever happened |

Others are building strong gates for agents, and some of them do things my code doesn’t. [Open Agent Passport](https://arxiv.org/abs/2603.20953) checks each tool call before it runs and signs the record. The [Sovereign Execution Broker](https://arxiv.org/abs/2606.20520) stands in front of production and refuses what its certificate doesn’t cover, provided production listens to no one else. [ZeroGate](https://arxiv.org/abs/2609.25443) makes an approval single use and spends it before the request leaves. [Proof of Execution](https://arxiv.org/abs/2607.05397) certifies a run only when it can be replayed and checked.

If you need something stopped, use a gate. A receipt is a witness. It works best beside a gate, and it is at its most useful on the day the gate let something through.

## Ten rules for anyone building this

The first edition had twenty, in capital letters. These are the ones I’d keep if I had to carry them in my head.

1. One receipt, one action.
2. The yes names the exact action, or the exact room. Step outside it and you need a new yes.
3. A yes to the project is not a yes to the step.
4. Write down what the yes was relying on. Check it again just before acting.
5. A yes is used once, even if the attempt fails.
6. Whoever says yes must hold the role at that moment, proven by a login and not by a name typed into a field. My code checks the role. The login has to be yours.
7. If the policy is silent, stop and name the missing decision. Don’t guess, and don’t let a model guess.
8. The one who acts can report. Only someone else can confirm.
9. When the basis changes later, reopen the question. Never undo, retry or repair by reflex.
10. A receipt never opens a door.

The field-by-field version, with the schema, the lifecycle and its limits, lives in [the repository](https://github.com/lumirosh/open-decision-receipt), next to the code that has to live up to it.

## What it doesn’t do, and how to prove me wrong

The code is a reference, not a product, and the receipt is a witness, by design. Your gate stops things. Your login proves who someone is. Your keys sign. Your bank moves the money. The receipt sits beside them and keeps what they don’t: which yes, to exactly what, and whether it still held.

It has two edges today. It matches the exact action, so it can’t yet read “up to 20,000”. And it has no field for a second party’s confirmation, so where rule 8 asks for one, it leaves the outcome open and says so.

And any witness can be lied to. If the evidence was false, it keeps a very tidy record of false evidence.

The question that decides whether any of this is worth the effort is simple. I haven’t answered it, and I haven’t seen anyone else do it either.

Take twenty real actions from last month. Give ten to a reviewer with your normal logs, tickets and chats. Give the other ten with receipts. Ask the same five things: who asked, who said yes, to what, was it still true, and did it happen.

Time them. Count how often they have to phone someone.

If the receipts don’t win clearly, don’t use them.

## Ask your system about invoice 7

Every business has one. A payment, a deployment, a change of access, an email that went to the wrong person.

Everything about the way out will be on file. The request, the approval, the login, the time.

Then ask what came back.

---

**Sources**

- [Open Decision Receipt](https://github.com/lumirosh/open-decision-receipt). The July version is commit [6e16b4d](https://github.com/lumirosh/open-decision-receipt/tree/6e16b4d15a5ee1dc4a3d420265aaf547a819867e)
- U. Uchibeke, [Before the Tool Call](https://arxiv.org/abs/2603.20953), 2026
- J. He and D. Yu, [Sovereign Execution Broker](https://arxiv.org/abs/2606.20520), 2026
- J. Rhodes and G. Kang, [Proof of Execution](https://arxiv.org/abs/2607.05397), 2026
- Z. Wang, [ZeroGate](https://arxiv.org/abs/2609.25443), 2026
- J. H. Saltzer, D. P. Reed and D. D. Clark, [End-to-End Arguments in System Design](https://web.mit.edu/Saltzer/www/publications/endtoend/endtoend.txt), 1984. The reason only the far end can confirm

*Second edition, December 2026. The first edition, version 1.2 of 29 July 2026, is the longer specification with the project and MCP profiles. A companion essay, [Information Flow Is Not Workflow](https://github.com/lumirosh/jayal/blob/main/information-flow-is-not-workflow.md), asks the same questions without any code.*

*Jayal Yadav is a systems security architect and the founder of LumiRosh.*
