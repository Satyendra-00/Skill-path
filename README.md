# SkillPath AI

SkillPath AI is a Flask web app that helps students understand their skills, find learning gaps, generate resumes, and get AI mentor guidance.
## 🔗 Live Platfrom Link
👉 https://skill-path-ai-xi.vercel.app/
## Features

- User signup and login
- Google OAuth login
- AI skill analysis using Gemini
- Personalized skill report with goals, gaps, projects, and courses
- Resume generation based on the latest skill report
- AI mentor chat
- Voice transcription and text-to-speech using ElevenLabs
- Institution dashboard for admins
- Supabase/PostgreSQL database support
- Ready for Vercel deployment

## Tech Stack

- Python
- Flask
- PostgreSQL / Supabase
- Google Gemini API
- ElevenLabs API
- HTML, CSS, JavaScript
- Vercel

## Project Structure

```text
SkillPath_Ai/
├── api/
│   └── index.py
├── static/
│   └── style.css
├── templates/
│   ├── dashboard.html
│   ├── index.html
│   ├── institution.html
│   ├── login.html
│   ├── mentor.html
│   ├── resume.html
│   └── signup.html
├── app.py
├── main.py
├── requirements.txt
├── vercel.json
├── .env.example
└── README.md
```

## Setup

### 1. Clone the repository

```bash
git clone https://github.com/your-username/Skill-path.git
cd Skill-path
```

### 2. Create a virtual environment

```bash
python -m venv venv
```

Activate it:

```bash
venv\Scripts\activate
```

On macOS/Linux:

```bash
source venv/bin/activate
```

### 3. Install dependencies

```bash
pip install -r requirements.txt
```

### 4. Create environment file

Copy `.env.example` and create a new file named `.env`.

```bash
cp .env.example .env
```

On Windows PowerShell:

```powershell
Copy-Item .env.example .env
```

Then update the values inside `.env`.

## Environment Variables

```env
GEMINI_API_KEY=your_gemini_api_key_here
GEMINI_MODEL=gemini-2.5-flash
ELEVENLABS_API_KEY=your_elevenlabs_api_key_here
ELEVENLABS_VOICE_ID=21m00Tcm4TlvDq8ikWAM
SECRET_KEY=change_this_to_a_random_secret
DATABASE_URL=your_supabase_postgres_connection_string
GOOGLE_CLIENT_ID=your_google_oauth_client_id_here
GOOGLE_CLIENT_SECRET=your_google_oauth_client_secret_here
GOOGLE_REDIRECT_URI=http://127.0.0.1:5000/auth/google/callback
ADMIN_EMAILS=owner@example.com
```

Do not upload your real `.env` file to GitHub.

## Run Locally

```bash
python main.py
```

Open the app in your browser:

```text
http://127.0.0.1:5000
```

## Admin Dashboard

To access the institution dashboard, add your admin email to `.env`:

```env
ADMIN_EMAILS=your-email@example.com
```

Then log in using that email and open:

```text
http://127.0.0.1:5000/institution
```

## Deploy On Vercel

This project includes `vercel.json` and `api/index.py` for Vercel deployment.

Before deploying, add the required environment variables in your Vercel project settings:

- `GEMINI_API_KEY`
- `GEMINI_MODEL`
- `ELEVENLABS_API_KEY`
- `ELEVENLABS_VOICE_ID`
- `SECRET_KEY`
- `DATABASE_URL`
- `GOOGLE_CLIENT_ID`
- `GOOGLE_CLIENT_SECRET`
- `GOOGLE_REDIRECT_URI`
- `ADMIN_EMAILS`

## Notes

- Use `.env.example` as a template only.
- Keep `.env`, database files, cache folders, and Vercel local files out of GitHub.
- The app creates required database tables automatically when it starts.

## License

This project is for educational use.
