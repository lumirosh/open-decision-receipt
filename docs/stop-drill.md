# Stop drill

Everyone tests the way in. Almost nobody tests the way out.

A stop is often written at two in the morning, by someone who doesn't remember the exact syntax. They write "stop this for everyone", or forget the brackets, or forget to say who. So that is what this drill writes.

```bash
dam-verify stop-drill examples/end-to-end-artifact-bundle/authority-basis.yaml
```

```text
STOP DRILL  cert_gated_deployment

release_workflow / high / deploy_certified_workflow
  if you                         new work    already approved  also stopped
  deny it by name                stopped     stopped           nothing else
  deny it for everyone (*)       stopped     stopped           2 of 2
  deny everything (*)            stopped     stopped           2 of 2
  deny it, forget the brackets   stopped     stopped           2 of 2
  deny it, forget to say who     stopped     stopped           2 of 2
  mark its rule revoked          stopped     stopped           1 of 2
  let its rule expire            stopped     stopped           1 of 2
  remove every approver          stopped     stopped           1 of 2

ops_agent / high / deploy_certified_workflow
  if you                         new work    already approved  also stopped
  deny it by name                stopped     stopped           nothing else
  deny it for everyone (*)       stopped     stopped           2 of 2
  deny everything (*)            stopped     stopped           2 of 2
  deny it, forget the brackets   stopped     stopped           2 of 2
  deny it, forget to say who     stopped     stopped           2 of 2
  mark its rule revoked          stopped     stopped           1 of 2
  let its rule expire            stopped     stopped           1 of 2
  remove every approver          stopped     stopped           1 of 2

monitoring_agent / low / read_status
  if you                         new work    already approved  also stopped
  deny it by name                stopped     stopped           nothing else
  deny it for everyone (*)       stopped     stopped           2 of 2
  deny everything (*)            stopped     stopped           2 of 2
  deny it, forget the brackets   stopped     stopped           2 of 2
  deny it, forget to say who     stopped     stopped           2 of 2
  mark its rule revoked          stopped     stopped           nothing else
  let its rule expire            stopped     stopped           nothing else
  Nobody approves this work, so taking approvers away does not stop it.

23 of 23 stops worked.
This drills the policy. It does not show that the system doing the work asks it first.
```

For every action the policy allows today, it writes the stop eight ways and asks three questions:

- **New work.** Can a new request still get through?
- **Already approved.** Can an approval given before the stop still be used? A screen can look right while yesterday's approval still works.
- **Also stopped.** What else went down with it? In the run above, only the exact denial never takes anything healthy along. Stopping more may be what you want at two in the morning. It's better to know before.

It also looks for the opposite: a stop that starts something. If two rules permit the same action, the engine refuses it, because it can't tell which one applies. Revoke one of them and the other is suddenly clear, so the action runs. If that other rule asks for no approver, nobody sees it. The drill prints `STARTED by this stop` and names the action.

The command exits with 1 if any stop didn't stop, or if one started something.

## It was tried on us first

We ran it on our own engine, with the policy above.

| Engine | Stops that worked |
|---|---|
| v0.2.0 RC6, as released | 8 of 23 |
| After a denial in one rule was made to win over a permission in another | 17 of 23 |
| After names had to match exactly | 23 of 23 |

In RC6, a separate rule that said "deny" was ignored if another rule said "allow". We had written that principle down for others before we checked it here.

## What it does not show

- It drills the policy and this engine. It doesn't show that the system doing the work asks them first.
- An action that doesn't run even without a stop is listed as not drilled. It isn't counted as stopped.
- It can't call back something already sent.
- Policies with observed conditions, or that need evidence the file doesn't carry, are not drilled.
- Nothing is changed on disk. No receipt or event is written.
