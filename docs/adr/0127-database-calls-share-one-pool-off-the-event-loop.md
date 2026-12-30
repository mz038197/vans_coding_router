# Database calls share one connection pool, and the calls of a lesson run off the event loop

Each call of the router's repository to Postgres takes a connection from one pool. The four `/internal/*` checks of the Partner Services and all `/v1/*` routes run their database calls in a group of threads for database work, not on the event loop. A test fails when a request to one of these routes opens a database connection on the event loop. The Portal, the sign-in, the Authorization Page and the Agent Lobby use the pool too, but they still call the database on the event loop.

Before this, each repository call that used the database opened at least one new connection. The router set no time limit in its code. Without a `connect_timeout` in `DATABASE_URL`, the default limit of psycopg applied: 130 seconds for each attempt. One chat with a Classroom API Key and a named model opened 11 connections. Most of these calls ran on the event loop. Thus one slow connection stopped all other requests, and also `GET /health`.

The pool keeps 2 connections and has a maximum of 8. A new connection has a limit of 5 seconds for each address. Each time a repository call takes a connection, it waits a maximum of 5 seconds for a free one. A test of a connection that gets no answer can add about 5 seconds. There are 16 threads, more than the connections, so up to 16 calls wait at the pool, which has that limit. More calls first wait for a free thread, and that wait has no limit of its own.

The router turns off automatic prepared statements. psycopg prepares a query after one connection runs it more than 5 times, and `executemany` prepares its query at once. A pool keeps its connections open, so many queries would reach that number. Prepared statements do not work with each version of PgBouncer, and Neon puts PgBouncer in front of its pooled address.

SQLite has no pool. Its calls on these routes also run in the database threads.

## Considered Options

- **An async database driver**: rejected. It needs a new version of all the repository methods, and SQLite uses the same methods.
- **The default threads of `asyncio.to_thread`**: rejected. On one CPU there are only 5, and DNS lookups use them too. A slow database would then stop each provider call that needs a new connection.
- **All routes off the event loop at once**: not now. The Portal, the sign-in, the Authorization Page and the Agent Lobby have 82 routes, and a lesson needs the other routes first. Until then, one slow database call from these pages can still stop all requests.

## Consequences

- Two requests to these routes can now use the database at the same time. Before this, only some calls, such as those of Live Calls and relayed sessions, ran in threads. A rule that needs one winner must hold in the database, with a lock or a unique key. State in memory that decides something, such as a limit or a slot, stays on the event loop.
- A Prompt Log and a Token Usage must be stored also when the program disconnects while the router stores them.
- After an outage, the next call must connect again within about 2 seconds, and at once when the pool has stopped its attempts. The pool doubles its waits between attempts, by default for 5 minutes, so the router lets it stop after 5 seconds.
- An idle connection can break without a sign. The router tests a connection before a repository call gets it. It throws a broken one away and takes the next one while the 5 seconds of the call last. If the network gives no answer, the test uses all of that time, and the call fails. The check of the pool itself waits longer after each broken connection, so a full pool of broken connections used up the 5 seconds. On Linux, `tcp_user_timeout` ends that test after about 5 seconds when the network gives no answer.
