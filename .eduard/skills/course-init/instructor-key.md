# The instructor's access key

Read only from `/course-init`: step 6 for an instructor with no working key, or step 3 when the Canvas window cannot sign an instructor in. The build, post and insights tools (`/atlas-build`, `/atlas-publish`, `/course-insights`) read Canvas with a key. A student never gets one (`/course-init` N2).

## Rules

- **K1 The key never reaches you.** The instructor creates it in Canvas and copies it; `token_store.py store-from-clipboard` reads the clipboard itself. Never ask them to paste it anywhere, never look at their screen while it is showing, and never echo or log around these commands.
- **K2 Ask first.** A key changes the instructor's Canvas account. Get a yes before the first step.
- **K3 This is the one place the user does technical steps.** One step per message, click by click, no assumed knowledge (`docs/voice.md` rule 1).

## 1. Ask

The key lasts 90 days: work out today + 89 days as a date and use it below as `<date>`.

> Since you teach this course, building and posting its curriculum map needs one more thing: a secure access key that lets me read your Canvas courses **as you**, and only what you can already see. (Canvas calls this an access token.) I only read with it, apart from posting the curriculum map when you ask me to. I look at your class's data only when you ask how the class is doing, and what I work out stays on this computer. One honest note: Canvas doesn't make weaker keys, so the key is as capable as your own sign-in. That is why it goes straight into your computer's secure storage, never appears in our conversation, stops working on `<date>`, and can be removed by you at any time in your Canvas settings. It takes about a minute. Shall I walk you through it?

These promises are about how this tool behaves, never about what the key can do (`docs/voice.md` rule 8). A no: row "not set up yet"; go back to `/course-init`.

## 2. Create it, in Canvas

In the Canvas window they are already signed in to. One step per message:

1. In Canvas, click **Account** on the left, then **Settings**.
2. Scroll to **Approved Integrations** and click **+ New Access Token**.
3. For Purpose type `EduARD`. For the expiry date choose `<date>`. Click **Generate Token**.
4. Canvas now shows a long key, once. Select all of it and copy it: ⌘C on a Mac, Ctrl+C on Windows. "Don't paste it anywhere, including here. Just tell me when it's copied, and I'll put it away safely without seeing it."

Canvas refuses the date: the school allows a shorter life. Ask them to pick the latest date Canvas accepts and tell you which, and use that as `<date>` from here on.

No **+ New Access Token** button: the school has turned key creation off. Row "not possible at your school"; say plainly that building and posting the map are not available here, and go back to `/course-init`.

## 3. Store it and switch over

The moment they say it is copied:

```
<python> .eduard/tools/token_store.py store-from-clipboard
```

Exit 0: stored, and the clipboard is cleared. Exit 3: the clipboard holds no key; ask them to copy it again, Canvas keeps showing it until they close that box. Exit 1: run it once more.

Then switch this copy to the key and check it:

```
<python> .eduard/tools/connect.py save mode=token minted_at=<now, ISO 8601 UTC> expires_at=<date>T23:59:59Z token_id:=null
<python> .eduard/tools/connect.py whoami
```

- `"connected": true`: "Your key is stored and working." If the Canvas window was used, close it with `<python> .eduard/tools/connect.py signout` and say: "I've closed the Canvas window; you won't need it again." Go back to `/course-init`.
- Not connected: the copy did not survive. If the Canvas window was used, switch back with `<python> .eduard/tools/connect.py save mode=browser`. Walk them through deleting the unused key (Settings, Approved Integrations, the `EduARD` row), then start again at section 2. Gently, and without blame.

## Without the Canvas window

For an instructor the window could not sign in. Sections 1 to 3 run the same, with two differences. In section 2 they open `<canvas_base_url>/profile/settings` in the browser they normally use and sign in there as usual; that lands on the Settings page of step 1. In section 3 there is no window to close, and a failed check leaves the copy unconnected: start again at section 2. Then save who they are from `whoami`'s answer:

```
<python> .eduard/tools/connect.py save user_id:=<id> "user_name=<name>" "python=<python>"
```
