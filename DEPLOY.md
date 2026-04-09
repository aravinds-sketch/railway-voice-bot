# Railway Voice Bot - Deployment Guide

## Overview

This deploys your AI voice bot to Railway for 24/7 operation.
Once deployed, anyone can call your Plivo number and talk to the AI.

## Prerequisites

1. **Railway Account**: Sign up at [railway.app](https://railway.app)
2. **Railway CLI**: Install with `npm install -g @railway/cli`
3. **Plivo Account**: With a phone number configured
4. **API Keys**: OpenAI and Deepgram

---

## Deployment Steps

### Step 1: Install Railway CLI

```bash
npm install -g @railway/cli
```

Or with Homebrew:
```bash
brew install railway
```

### Step 2: Login to Railway

```bash
railway login
```

### Step 3: Initialize Project

Navigate to this folder and create a new Railway project:

```bash
cd ~/Desktop/Tech\ Ramp-up/projects/week2/railway-voice-bot
railway init
```

Select "Empty Project" when prompted.

### Step 4: Set Environment Variables

Add your API keys in Railway:

```bash
railway variables set OPENAI_API_KEY=sk-your-key-here
railway variables set DEEPGRAM_API_KEY=your-deepgram-key
railway variables set WS_PORT=8081
```

Or set them in the Railway dashboard under Variables.

### Step 5: Deploy

```bash
railway up
```

Railway will:
1. Build your Docker image
2. Deploy to their servers
3. Provide a public URL

### Step 6: Get Your URL

After deployment, get your URL:

```bash
railway domain
```

Or check the Railway dashboard. It will look like:
`https://railway-voice-bot-production-xxxx.up.railway.app`

### Step 7: Configure Plivo

1. Go to [console.plivo.com](https://console.plivo.com)
2. Navigate to **Voice** → **Applications**
3. Create a new application or edit existing
4. Set **Answer URL**: `https://your-railway-url.up.railway.app/answer`
5. Set **Method**: POST
6. Save and assign to your phone number

### Step 8: Test It!

Call your Plivo phone number. You should hear:
> "Hi! Thanks for calling Sunshine Medical Center. How can I help you?"

---

## Useful Commands

```bash
# View logs
railway logs

# Check status
railway status

# Open dashboard
railway open

# Redeploy after changes
railway up

# View environment variables
railway variables
```

---

## Troubleshooting

### "Connection refused" errors
- Make sure both HTTP (8080) and WebSocket (8081) ports are exposed
- Check that the Railway deployment is healthy

### No audio response
- Verify OPENAI_API_KEY and DEEPGRAM_API_KEY are set correctly
- Check logs: `railway logs`

### Call drops immediately
- The Answer URL might not be correct
- Check Plivo console for error messages

---

## Cost Estimate

**Railway**: Free tier includes $5/month credit
- This bot uses minimal resources (~$3-5/month)

**API Costs per call** (approximate):
- Deepgram STT: ~$0.01/minute
- OpenAI GPT-4o-mini: ~$0.002/call
- OpenAI TTS: ~$0.015/1000 chars

**Total**: About $0.05-0.10 per call

---

## Architecture

```
[Phone] → [Plivo] → [Railway (your bot)]
                          │
                          ├── Deepgram STT
                          ├── OpenAI GPT-4o-mini
                          └── OpenAI TTS
                          │
                    [Phone (caller hears AI)]
```

Your bot runs 24/7 on Railway and handles:
- Incoming calls via Plivo webhooks
- Real-time audio streaming via WebSocket
- AI conversation with OpenAI
- Speech synthesis back to caller
