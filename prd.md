# Video Detectors

I would like to build a video surveillance system where video streams emenated from IP-based cameras (using RTSP) are analyzed for the following detections (more detections are possible to add in the future):
- Firearm Detections
- Fire Detection
- Crowd Detection

## System

The system must be centrally managed and allows admins to:
- support multiple tenants
- Support multiple appliances per tenant
- add/remove/enable/disable cameras per appliance per tenant
- attach detectors to each camera. For example, camera A might have all 3 detections on it while Camera B might have a single detection.
- surveillance per camera can be paused for a period of time.
- Newly-added cameras must be quickly discovered so their streams can be analyzed.
- Failing cameras must generate admin notifications in the form of an email or UI-based notification.    

## Sub-systems

The system consists of several sub-systems:pwd
- Cameras: enterprise-based cameras scattered throughout the building. They suppport RTSP protocol.
- Appliance-like: virtual pods to serve as on-prem appliances:
    - belong to a single tenant
    - connect to the cameras and pull their streams. 
    - record 5-second worth of video and save into MP4 files. 
    - send each generated MP4 file for backend inference processing. 
    - must be smart enough to not send MP4 files of stagnant cameras. 
    - connect with the configuration backend via API Endpoints
    - auto-detect failing cameras
    - auto-pair with newly-added camera
- Inference-backend: virtual pods to serve as Cloud-based inference processing:
    - receive the MP4 files via an API Endpoint
    - run each detection parallely 
    - abort a video detection processing if a detection is confirmed
    - capture the detected frame and alert a human to review the detected frame(s). 
    - if a human confirms detection(s), notify some downstream systems via a webhook alert trigger (not necessarly part of this system). 
    - track human-approvals, confirmations, alerts and webhook triggers
    - connect with the configuration backend via API Endpoints
- Configuration-backend: virtual pods to serve as Cloud-based centarl configuration:
    - expose API Endpoints to retrieve tenant-based configuration:
        - cameras 
        - appliances
        - Webhooks
        - Etc
    - sits in front of a database

- UI: allows admins to centrally manage the surveilance system 

## Proposed Tech Stack

- Appliances: given that we need to support multiple cameras per pod (preferrably 40 cameras), I propose Golang as the main engine that handshake with cameras, pull their streams, record them and send candidate MP for backend processing. Appliances must be able to detect failures and respond to new additions. There could be dedicated management appliances whose job is to detect orphaned cameras or appliance failures. Place code in `appliance` folder
- Inference-backend: I would like to use Google ADK workflows (adk-python) to handle this backend inference. Uisng Gemini models for each detection type, each  arriving MP4 would be processed parallely for each detection type. If any produced a detection, a human request is fired. Once the human confirms the detection, a webhook is triggered (as configured in the tenant). In the same project folder, I have a [sample scaffolded ADK agent](./my-first-agent/) that I would like the ADK agent to be modeled after. This makes it easier to deplloy to Google Cloud. Place code in `inference-backend` folder
- Configuration-backend: Python Fast API with SQL lite database for now. Place code in `configuration-backend` folder.
- UI: React-based. Place code in `frontend` folder

