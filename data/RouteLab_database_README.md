# RouteLab measurement database

This SQLite database stores observations for investigating gaming latency increases after 18:00 in Algeria.

## Files
- `RouteLab_measurements.db` — SQLite database with sessions, ping measurements, discovered game endpoints, traceroute hops, and observations.

## Current contents
- One session: 2026-12-14 (evening, Africa/Algiers).
- League of Legends ARAM and Valorant Deathmatch measurements.
- Candidate game-server UDP endpoints and route hops.
- ICMP baselines to 1.1.1.1 and 171.75.8.87.
- Explicit caveats about ICMP filtering and traceroute timeouts.

## Important interpretation rules
- A timeout to a game server by ICMP does not prove game packet loss.
- A traceroute hop timing out does not prove the route is broken.
- A high response time from an intermediate hop does not, by itself, prove that hop is causing end-to-end game latency.
- Game endpoint IPs are recorded as strong candidates based on repeated bidirectional UDP traffic associated with the game's local UDP port. They are not independently verified by the game vendor.
- Compare measurements taken at similar times and under similar conditions. Record the game, mode, server/region if known, in-game ping, connection type, and whether another device was using the network.

## Tables
- `sessions`: one row per testing session.
- `measurements`: ping samples and in-game ping observations.
- `endpoints`: process IDs, local UDP ports, and candidate remote game endpoints.
- `traceroute_hops`: individual hops and up to three probe times.
- `observations`: findings and interpretation notes.

## Adding future data
For future sessions, add a row to `sessions`, then insert measurements, endpoints, hops, and observations using that session's `session_id`. Keep raw output or screenshots separately when possible; record the exact local time and whether the test was before or after 18:00.
