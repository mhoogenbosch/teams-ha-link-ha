# Install from Home Assistant

[← Back to the README](../README.md)

With an app whose installed copy announces `update_install` (app 0.3.2 or newer), the
update entity of the PC gets an **Install** button (and `update.install` works on it). It asks the app to look for
the update now. **It never installs by itself:** what happens is decided on the PC, by the
app's **Updates** setting (page **General**), which Home Assistant cannot change:

| Updates on the PC | What Install does | Answer |
|---|---|---|
| Install automatically | The app looks now, downloads and checks the update, and installs it at the next quiet moment (not in a meeting or call, camera and microphone off) | `waiting` |
| Ask before installing | The app looks now and shows its Install/Later question on the PC; only the user's Install installs | `asked` |
| Do not check | Refused | `disabled` (error) |

Home Assistant sends no download link, file or version: the app asks GitHub itself and
checks the download with its own signature checks. The action ends when the app has the
update waiting or the question on the PC; the new version shows up in the entity once the
app has restarted with it. The attribute `install_result` keeps the last answer:
`checking`, `waiting`, `asked`, `up_to_date`, `failed`, `disabled`, `busy`, `rate_limited`,
`not_available`, `version_refused` or `no_answer`. Every answer other than `waiting` and
`asked` is also an error of the action, with the reason:

- `up_to_date`: the app found no newer version (GitHub and the app may differ for a few
  minutes after a release);
- `failed`: the check, download or verification failed, or GitHub asked the app to wait
  before it looks again; the app's log says why;
- `busy`: the app is checking, downloading or installing right now; it answers this at
  once, so try again in a few minutes;
- `rate_limited`: more than 3 requests, then more than one per 10 minutes;
- `not_available`: the running app is not the installed copy;
- `version_refused`: this version failed a check or did not start before; the app tries
  it again after a restart, or with **Check for updates** on the PC;
- `no_answer`: no answer within 30 seconds, or no final answer within 10 minutes after
  the app started looking. A later answer still updates `install_result`.

An offline PC, a broker that is not connected, or a second request while one waits are
errors right away. See [Broker security](broker-security.md) for who may send these
requests.
