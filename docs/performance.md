# Performance

The targets below compare Blitnoï with Streamlit running the same app on the
same hardware. The last column comes from the [benchmarks](../bench/README.md)
of 2026-09-17,
run on one idle machine (Intel Core i7-14700F, Python 3.13, and
free-threaded Python 3.15t for Blitnoï in the ramp-up, Streamlit 1.64) with
eight apps, from a minimal page to a page with a widget of every kind.

| Metric | Target versus Streamlit | Measured so far |
|---|---|---|
| Server memory per idle session | 10× to 100× lower | 1.6× to 2.6× lower for a minimal app with 100 to 5,000 sessions (23–30 KiB versus 49–60 KiB) |
| Time to first paint, cold page load | 2× to 5× faster | 3.8× to 5.3× faster; the app is displayed 3.4× to 5.8× sooner, and the frontend goes compressed (the largest script as 75 KiB instead of 802 KiB) |
| Latency of a widget interaction | 2× faster at p50, 10× at p99 | Moving a slider in an app of 17 widgets: 44× to 67× faster at p95, from 1 to 100 users. In apps whose script does real work (pandas, charts), 3.3× to 15× faster at p95 for one user, and 6.2× to 19× with 10 to 50 users |
| Concurrent WebSocket sessions per core | 10×+ more | Both hold 5,000 idle sessions without errors, under 1 % CPU. Blitnoï opens 1,600 to 4,400 sessions per second however many are open, Streamlit 47 with 100 open and 5 with 5,000; with 5,000 open, one more user's interaction takes 0.5 ms against 354 ms |
| Static asset throughput | Bounded by network, not CPU | 6.9× to 104× more requests per second, compressed with Brotli, with 47× to 446× less server CPU per request. Streamlit takes about 44 ms to answer each request |
| Throughput under overload | Flat plateau, no collapse | Streamlit plateaus at 33 to 60 runs per second on one core in the apps where the framework's work dominates; Blitnoï serves 8,000 to 12,600 reruns per second from 50 to 250 users of the minimal app. Where the script dominates, Blitnoï on Python 3.13 runs one script at a time: 4.4× to 10.9× Streamlit's throughput with 10 to 50 users. With 10 more users arriving each second on the page of every widget, up to 1,000, Streamlit serves 11 users and keeps no session open; Blitnoï keeps all 1,000 without a failure, and serves 250 before its p95 passes 1 s |
| Parallel script execution | Use every core | In that ramp-up, on free-threaded Python 3.15t, Blitnoï serves all 1,000 users without saturating, 498 interactions per second at the peak with a p95 of 113 ms, on up to 8.7 cores: 4.0× the users and 6.1× the interactions of Python 3.13. Python 3.14t saturated at 300 to 400 users, its threads queued on a lock of the interpreter |

The benchmarks also show that importing Blitnoï is 3.0× faster than importing
Streamlit, and that its server is ready 1.7× sooner; with Plotly installed,
Streamlit imports it at once, and Blitnoï only once the app does. Once the
browser has cached the frontend, Blitnoï still displays a page 1.2× to 1.9×
sooner. Under load, Blitnoï's peak memory in the light apps is 71 to 80 MB,
against 70 to 101 MB for Streamlit, and includes the frontend bundle Blitnoï
keeps in memory. With 50 users of the apps that build data, it is 1.4× to
2.0× lower.

User script execution time is still bound by Python itself. Blitnoï removes the
overhead around your code; it does not make `pandas` faster.
