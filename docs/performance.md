# Performance

The targets below compare Blitnoï with Streamlit running the same app on the
same hardware. The last column comes from the [benchmarks](../bench/README.md)
of 2026-12-23,
Blitnoï 0.30.0 against Streamlit 1.69.0, run on one idle machine (Intel Core
i7-14700F, Python 3.13, and free-threaded Python 3.15t for Blitnoï in the
ramp-up) with ten apps, from a minimal page to a page with a widget of every
kind.

| Metric | Target versus Streamlit | Measured so far |
|---|---|---|
| Server memory per idle session | 10× to 100× lower | Not reached: 1.5× lower for a minimal app with 100 sessions (39 KiB versus 60 KiB), and the same from 2,500 sessions on (48–50 KiB versus 49 KiB) |
| Time to first paint, cold page load | 2× to 5× faster | Not reached: from 1.1× faster to 1.5× slower (156–238 ms versus 156–178 ms). The app is displayed 1.2× to 1.7× sooner in nine apps of ten, and 1.1× later in the page of every element. The frontend goes compressed (the largest script as 716 KiB instead of 2,209 KiB) |
| Latency of a widget interaction | 2× faster at p50, 10× at p99 | Moving a slider in an app of 17 widgets: 23× to 65× faster at p95, from 1 to 100 users. In the apps that build data and charts, 2.4× to 10× faster at p95 for one user, and 6.0× to 23× with 10 to 50 users; in the page of every element, 1.5× to 2.5× |
| Concurrent WebSocket sessions per core | 10×+ more | Both hold 5,000 idle sessions without errors, at some 2 % CPU or less. Blitnoï opens some 119 sessions per second however many are open, Streamlit 45 with 100 open and 5 with 5,000; with 5,000 open, one more user's interaction takes 0.4 ms against 338 ms |
| Static asset throughput | Bounded by network, not CPU | 7.2× to 109× more requests per second, compressed with Brotli, with 12× to 551× less server CPU per request. Streamlit takes about 45 ms to answer a request for the page, even alone |
| Throughput under overload | Flat plateau, no collapse | Streamlit plateaus at 36 to 56 runs per second on one core in the apps where the framework's work dominates; Blitnoï serves 8,700 to 11,600 reruns per second from 50 to 250 users of the minimal app. Where the script dominates, Blitnoï on Python 3.13 runs one script at a time: 4.3× to 12.7× Streamlit's throughput with 10 to 50 users, and 1.4× to 2.5× in the page of every element. With 10 more users arriving each second on the page of every widget, up to 1,000, Streamlit serves 25 users and keeps no session open; Blitnoï keeps all 1,000 without a failure, and serves 300 before its p95 passes 1 s |
| Parallel script execution | Use every core | In that ramp-up, on free-threaded Python 3.15t, Blitnoï serves all 1,000 users without saturating, 493 interactions per second at the peak with a p95 of 157 ms, on up to 9.9 cores: 3.3× the users and 4.7× the interactions of Python 3.13. Python 3.14 with its JIT compiler serves 320 users, hardly more than 3.13 |

The benchmarks also show that importing Blitnoï is 2.4× faster than importing
Streamlit, and that its server is ready 1.5× sooner. Once the browser has
cached the frontend, Blitnoï displays most pages about as soon as Streamlit,
up to 1.1× sooner; the page of large tables comes 1.5× sooner, and the page of
charts 3.4×. Under load, Blitnoï's peak memory in the light apps is 82 to
95 MB, against 76 to 110 MB for Streamlit, and includes the frontend bundle
Blitnoï keeps in memory. With 50 users of the apps that build data, it is 1.6×
to 4.0× lower, but 1.3× higher in the page of every element.

Compared with the run of 2026-09-17, against the Streamlit of that day, three leads
have shrunk. Streamlit's first paint went from some 560 ms to some 160 ms,
and Blitnoï's from 106–150 ms to 156–238 ms. Blitnoï opened 1,600 to 4,400
sessions per second, against some 119 now. Its idle sessions took 23 to
30 KiB, against 39 to 50 KiB now.

User script execution time is still bound by Python itself. Blitnoï removes the
overhead around your code; it does not make `pandas` faster.
