# EduARD

**EduARD** (Educational Adaptive Retrieval from Domain-graphs) is a course companion that lives inside an AI assistant you already have: Claude Code or OpenAI's Codex, on a Mac or a Windows PC. You download this folder, connect it to your Canvas course once, and from then on the assistant knows your course's shape: what is taught, when, where every material lives, and how the ideas connect. It reads the real course materials from Canvas with your own access, and it behaves the way your instructor asked it to. For a student, it is a tutor and teaching assistant that remembers you. For an instructor, it is a teaching assistant who sets the course up before the term, and an analyst who can answer questions about how the class is doing during it. Students and instructors use the same folder, so each can see exactly what the other gets.

**Why one companion, not a chatbot per subject.** A course chatbot built as a custom assistant holds only a limited set of uploaded files, too few for a whole course, and it is not connected to Canvas: staff upload each week's files a second time, and the bot does not know what the course has released or when a topic is taught. The usual workaround is one bot per subject, so students must pick the right one, and a question that spans subjects falls between bots. EduARD is one companion for the whole course. It reads Canvas directly, as each person, follows the course as it is released, and has good teaching practice written in from the start.

## How it works

![A student question goes to the topic matcher, fed by the curriculum map and this year's links, then to a skill, fed by released materials read live from Canvas. The skill's work splits into the answer to the student and background tasks that link newly released files to the map and record topics in the notebook.](docs/figures/answer-path.svg)

*How a question is answered.*

1. **A map of the whole course, built before the term.** The instructor runs EduARD over a complete offering of the course (last year's, usually). It reads every material it can (videos and recordings are listed by title) and builds the **curriculum map**: the topics the course teaches, which materials teach each, and how the topics build on one another. A short conversation with the instructor adds a teaching note: how strict to be about topics not yet reached, what tone to take, what to emphasise. The instructor posts both to Canvas, and every student's copy picks them up.
2. **It keeps pace with the term.** At the start of each session, and on your next message once its last check is over six hours old, it checks what you can see in this year's Canvas course and lines each newly released file up with the map. A file that matches last year's is linked to its topics at once. A new or changed page or file is read once by your own copy, when a question first touches it or as soon as it is posted for this week or next; videos and recordings are listed by title. So it always knows which topics the course has covered and which are not open yet.
3. **It finds what answers your question.** Your question's words are matched against the topics on the map, and the map points to the released materials that teach them. Everything in that step is done on your computer, in a moment, with no AI model involved.
4. **It answers first, and reads more in the background.** It reads the materials that carry the answer and answers in the first lines, with links to the real Canvas pages. It makes you wait only for a newly posted file that may be the only source on your topic; anything else new is read after the answer, in the background, and if a file that may have been the only source changes the answer, you get a short follow-up.
5. **It teaches the way a good tutor would.** It answers from the course's released materials, with its own knowledge only as a short, labelled aside. It answers facts and mechanisms directly and guides you through the harder reasoning questions rather than doing them for you, ends on one question or offer rather than a recap, and, for a topic the course has not reached, gives a sentence or two to hold the idea, says it isn't open yet (with the date only if Canvas shows one), and offers to firm up what that topic builds on.

The details, with diagrams of how the pieces work together, are in [docs/architecture.md](docs/architecture.md).

## For students

1. **Get the folder.** On this page, click the green **Code** button, then **Download ZIP**. Open the download to unzip it, and move the folder somewhere easy to find, such as Documents. (If you already clone projects from GitHub, cloning works just as well.)
2. **Open it in your assistant.**
   - **Claude Code:** in the Claude desktop app, start a Claude Code session and choose this folder as the one to work in.
   - **Codex:** in the Codex app (or `codex` in a terminal), open this folder. When Codex asks whether to trust the folder, say yes, and when it asks to approve the folder's hook, approve it: that is what lets the companion remember where your course stands.
3. **Connect to Canvas.** Type `/course-init` in Claude Code, or `$course-init` in Codex, and press Return. Tell it your school's Canvas web address, and a browser window opens with your school's usual Canvas sign-in. Sign in there yourself, the way you always do. The assistant never sees your password or anything you type there. Then pick your course.
4. **Wait a minute.** It picks up your course's curriculum map, which your instructor posts in Canvas: what the course teaches, when, and where everything lives. If the map is not posted yet, the companion tells you.
5. **Ask anything**, in your own words: *"What's due this week?"*, *"Where are the slides from Tuesday?"*, *"How does this week's topic connect to last week's?"*, *"Quiz me on this week."*

You set up only once. Each time you come back, the companion opens that window again and you sign in to Canvas the same way; keep the window open while you work. You never need to name a command, but if you like direct control you can type `/course-lookup`, `/course-explain`, `/study-coach` or `/course-notebook` (in Codex, `$` instead of `/`).

### What it does for you

- **Finds things.** Where a reading lives, what a session covered, what is due and when, with the real Canvas link every time.
- **Explains from the real materials.** It opens the materials your course has released, reads them, and explains from them, connecting subjects when a topic spans several. For a topic that is not open to you yet, it gives you the date when your course's Canvas shows one, and offers to firm up what it builds on.
- **Coaches you through practice.** Practice questions in the formats you choose, flashcards, review outlines and study plans, all built from your course's materials. It walks you through practice questions one at a time, with feedback on every answer.
- **Remembers where you are.** It keeps a private notebook on your computer of what you have practised and which topics look solid or shaky, and uses it to pitch practice and explanations at the right level. Ask *"what do you think I know?"* whenever you like, and correct it in your own words.

### What it will never do

- **See your grades.** It never looks at grades, scores or submissions, yours or anyone else's.
- **Do your assignments for you.** It does the thinking with you in full: what the materials say, how they connect, what to look at next. The sentences you hand in stay yours, so no essays, written answers, reflections or discussion posts.
- **Share anything from your computer.** Your notebook and settings stay in your copy of the folder. The companion never emails, uploads or posts them anywhere, and your instructor sees your notebook only if you choose to show it.

## For instructors

1. **Get the folder and open it in Claude Code or Codex**, as in steps 1 and 2 for students. Building the map reads every material, which runs faster on a Mac (Windows has no built-in way to read text from a PDF, so the assistant reads those pages itself).
2. **Run `/course-init`** (`$course-init` in Codex; the same `$` for every command below) and connect to this year's course. Canvas tells the companion that you teach it; teachers, TAs and course designers all count as instructors.
3. **Run `/atlas-build`** and point it at a complete course record: last year's offering in the usual case, or this year's course if every material is already staged. Expect it to take a while, since it reads every material. At the end it asks you a few questions, the way a new teaching assistant would: how strict to be about topics not reached yet, what tone to take with students, what to emphasise or steer away from, and what to say about exams. Your answers become a short teaching note that every student's companion follows.
4. **Post it when you say so.** It posts the curriculum map to your current course's Files in Canvas (`/atlas-publish`), where each student's companion picks it up. After that you need not touch it: the live course shows what is released, week by week.

During the term, `/course-insights` answers questions about how your class is doing from your own course's Canvas data, the way a data analyst would: how much study time students report on a survey, who has not attempted a readiness quiz, which questions the class missed most, how self-reported preparation relates to quiz scores. It only reads, it runs only for instructors, and it keeps its results in a folder on your own computer that is never shared. A student it names appears as a flag for your follow-up, with the evidence beside the name, never as a label. This is for teaching your own course. If you intend to use the data for research or publication, get your institution's research ethics review first, before any data is read.

## Privacy in one screen

These hold no matter what, for students and instructors alike.

1. **You sign in, not the assistant.** You sign in to Canvas yourself, in a browser window the companion opens. The assistant never types, clicks or reads your password or sign-in codes. A student never needs an access key. An instructor creates one in their own Canvas settings to build and post the curriculum map, and it never appears in the conversation.
2. **It only reads Canvas.** It never submits, posts, messages or changes anything in your course. The only thing it ever adds to Canvas is the curriculum map an instructor chooses to post (one file, and one course page called EduARD that says where the file is).
3. **What it keeps stays on your computer.** A student's notebook, an instructor's analyses and your connection settings stay in your copy of the folder, and so does the curriculum map (apart from the copy an instructor chooses to post to their own course). None of it is ever added to the shared project here on GitHub, and the companion never emails, uploads or exports it.
4. **Students never see performance data**, their own grades included. Instructors see their own course's data only when they ask for an analysis, and that ability refuses to run for students.
5. **It describes; it does not copy.** It puts course materials in its own words and never repeats more than a short phrase (25 words) from any of them. What it reads to answer a question is not kept afterwards.
6. **It works with any school's Canvas.** Your school's Canvas address and your course come from your own settings. Nothing about any school is built in.
7. **It stays in its folder.** Apart from an instructor's access key in the computer's secure storage, the only thing it writes anywhere else on your computer is short-lived working files in a temporary folder, your assistant's own or your computer's (a course file while it is read, the curriculum map as it arrives, the class data behind an instructor's analysis), each deleted as soon as it has been used.
8. **People make every change to this project.** The companion never publishes changes to the shared project on GitHub; a person reviews and makes each one.

One thing does leave your computer, as with any use of an AI assistant: the conversation itself, including course text read during it, goes to the assistant's maker (Anthropic for Claude Code, OpenAI for Codex) under your own account. Your school decides which assistants its course materials and student records may be used with, so check its guidance on AI tools first, especially before analysing student data, and use your school-provided account where it has one.

## Requirements

- **An assistant:** Claude Code (in the Claude desktop app, signed in to your Claude account) or Codex (the Codex app, or the Codex CLI, signed in to your ChatGPT account).
- **A Canvas course you are enrolled in**, as a student, or as a teacher, TA or course designer. Any school's Canvas works.
- **A Mac or a Windows PC with Chrome, Edge or Brave installed.** You sign in to Canvas in a window of that browser; Edge comes with Windows. An instructor's access key goes into the computer's built-in secure storage: the Mac's keychain, or Windows Credential Manager.
- **Python 3.9 or newer**, which the companion uses behind the scenes; you never run it yourself. Macs include it (if your Mac offers to install its developer tools the first time, say yes). On Windows, install it from python.org, keeping the "py launcher" option ticked.

## Where to read more

- [docs/architecture.md](docs/architecture.md): how it works, with diagrams of how its parts are coordinated.
- [docs/answering-guide.md](docs/answering-guide.md): the teaching rules every answer follows.
- [docs/privacy.md](docs/privacy.md): every privacy and security question, answered in detail.

## Status

In pilot at one institution, a first-year medical course; built to work with any Canvas instance.
