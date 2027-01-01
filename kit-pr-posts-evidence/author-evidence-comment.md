[kit:author-evidence marker]
### Evidence (Agent's `kit test-drive` on 7257143; advisory, the Runner's evidence comment is the one that counts)

**greets the user** (advisory): works
`sh tests/proofs/greet.sh`
- [app-output.log](https://github.com/agent/app/blob/ef7070e5e71a53610612dc4df19b9526e36c7839/greets-the-user/app-output.log?raw=true) (full file):
```
hello again
```
- [journey.txt](https://github.com/agent/app/blob/ef7070e5e71a53610612dc4df19b9526e36c7839/greets-the-user/journey.txt?raw=true) (full file):
```
CLI
$ python3 app/main.py
hello again
```
- [result.json](https://github.com/agent/app/blob/ef7070e5e71a53610612dc4df19b9526e36c7839/greets-the-user/result.json?raw=true) (full file):
```
{"said": "hello again"}
```

**predicts flight** (required): works
`sh tests/proofs/flight.sh`
- [journey.txt](https://github.com/agent/app/blob/ef7070e5e71a53610612dc4df19b9526e36c7839/predicts-flight/journey.txt?raw=true) (full file):
```
claim=Gravity changes height while horizontal speed stays constant.
action=Launch from 10 m with velocity (2,-1,0) m/s and record time and position every 0.5 s.
observed=All three samples matched within 0.001 m. Final position (2,-1,5.1) m.
```
- [observations.txt](https://github.com/agent/app/blob/ef7070e5e71a53610612dc4df19b9526e36c7839/predicts-flight/observations.txt?raw=true) (full file):
```
0.0 0.000 0.000 10.000
0.5 1.000 -0.500 8.775
1.0 2.000 -1.000 5.100
```

<!-- kit:author-summary eyJkaXJ0eSI6IGZhbHNlLCAiZXZpZGVuY2VfY29tbWl0IjogImVmNzA3MGU1ZTcxYTUzNjEwNjEyZGM0ZGYxOWI5NTI2ZTM2Yzc4MzkiLCAiaGVhZCI6ICI3MjU3MTQzNTRhNTNmMGQyODg4ODE3MWExNWYwYzNkOWM0OTRkYjU0IiwgInJlc3VsdHMiOiBbeyJjYXB0dXJlIjogIjEyZDQ1Y2NiZmNkM2RmNzBjNTI4NmVmYzBiNTlmYWM0Nzg1MmVlODU5MzQwZWFiY2ZjNzMzMGIxMGJmMTZkMmQiLCAiY29tbWFuZCI6ICJzaCB0ZXN0cy9wcm9vZnMvZ3JlZXQuc2giLCAiZmVhdHVyZSI6ICJncmVldHMgdGhlIHVzZXIiLCAiam91cm5leSI6ICJDTEkiLCAia2luZCI6ICJmZWF0dXJlIiwgIm9rIjogdHJ1ZX0sIHsiY2FwdHVyZSI6ICI4YTZjZTkzNjczY2ZlZWQwOWZhZTdlMDU4MjVlNDRhNmI0OGY0OTkzOTk4YjBlMjE2ZWI5NzRhNjUwN2MzZWM0IiwgImNvbW1hbmQiOiAic2ggdGVzdHMvcHJvb2ZzL2ZsaWdodC5zaCIsICJmZWF0dXJlIjogInByZWRpY3RzIGZsaWdodCIsICJqb3VybmV5IjogImNsYWltIiwgImtpbmQiOiAiZmVhdHVyZSIsICJvayI6IHRydWV9XX0= -->
