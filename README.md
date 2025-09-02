# Facebook Live — Ultra-Simple Guide

## 1) Start the app
- In the project folder:
  ```bash
  python -m venv .venv && source .venv/bin/activate   # Windows: .venv\Scripts\activate
  pip install -r requirements.txt
  cp .env.sample .env   # then edit FB_APP_ID / FB_APP_SECRET
  python app.py
  ```
- Open: **http://localhost:5000**

## 2) Log in
- Click **Login with Facebook**.
- Approve the permissions.
- (Dev mode: only Admin/Developer/Tester accounts can log in.)

## 3) Create the Live
- Choose **Profile** or **Page**.
- If Page, pick your Page.
- (Optional) Title/Description.
- Click **Create Live & Get Ingest URL**.

## 4) Copy the FFmpeg command
- The page shows 2 commands (macOS/Linux and Windows).
- Replace `/path/to/video.mp4` with a real file path on **your** computer.

Example (macOS/Linux):
```bash
ffmpeg -re -i "/path/to/video.mp4" -vf scale=1920:1080   -c:v libx264 -preset veryfast -g 60 -keyint_min 60 -sc_threshold 0 -pix_fmt yuv420p   -b:v 6000k -maxrate 6000k -bufsize 4M -r 30   -c:a aac -b:a 160k -ar 44100 -ac 2 -f flv "rtmps://live-api-s.facebook.com:443/rtmp/FB-..."
```

> Tip: In OBS you can also paste the **Server** (before last `/`) and the **Stream Key** (after last `/`).

## 5) Stream
- Run the command in your terminal (or OBS).

## 6) End the Live
- Stop FFmpeg (Ctrl+C) **and/or**
- Click **End Live on Facebook** in the app.

That’s it!