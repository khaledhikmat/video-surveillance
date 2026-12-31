General:
- [x] Should we maintain Microservice architecture or create a shared library to access the database for example?

Inference Layer:
- [ ] Needs a service to access the Configuration backend instead of issuing HTTP requests on the fly.
- [x] Why we did not use the `set_detector_callable` to set the mockup detector? 
- [x] Why not use the ADK parallel task instead of conjuring our own? Is it because the of the `Strict first-hit early abort`. Should we support a no-abort mode? How does that impact the code? i.e. `@node(parallel_worker=True)`
- [ ] Support parallel detection and No-abort mode
- [ ] Support ASYNC Inference
- [ ] Support Cloud bucket Upload Pattern
- [ ] Support Queuing and multiple consumers 
- [ ] Capacity impact:
    - [ ] How long is each video expected to take in order to upload from the appliance to the inference backend?
    - [ ] How many inference backend instances we need to serve 40 cameras?
- [x] We need a step to ask the LLM to describe the detected frame. It already does.
- [ ] Implement custom OTEL Metrics => Cloud Monitoring => Metrics Explorer for custom metrics
- [ ] Support local models

User Interface:
- [x] Protect the UI using Cloud Run IAP