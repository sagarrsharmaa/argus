# Deployment

There are two versions:

- **The full version** runs on your own computer: `make demo`, then <http://127.0.0.1:8000>. Do not host it.
- **The public copy** is a folder of static files that you can put on a web host. The simulator and the fixed rules run inside each visitor's browser, so every tab has its own shop and there is no server of ours. It has no AI, no voice and no search for hidden weaknesses.

## Publish the public copy

1. Build and check it from the repository's main folder:

   ```bash
   make public
   ```

   To add a link to a video of the full version, run `PUBLIC_VIDEO_URL=https://... make public` instead. The first build downloads five Python packages.

2. **Go on only if it prints "Leak check passed".** Otherwise do not publish the folder.

3. Deploy from inside the finished folder:

   ```bash
   cd frontend/dist-public
   vercel --prod
   ```

   - **Never deploy from the main folder, and never use Vercel's Git import.** Both would use the whole repository instead of the checked files. If Vercel offers to connect a Git repository, say no.
   - Each build empties `dist-public`, including Vercel's `.vercel` link. When Vercel asks again, link to the existing project and pick the same one. Otherwise you get a second project with another address.

4. Check that the security headers are live:

   ```bash
   curl -sI https://YOUR-ADDRESS/ | grep -i content-security-policy
   ```

   It must print a line with `default-src 'none'`. If it does not, take the page down: the headers from `vercel.json` are missing. Their source is `frontend/public-demo/vercel.json`.

5. Open the address in a private window, to see what visitors see. Press **Break it** and follow the story to the end. If Vercel asks for a login, change Deployment Protection in the project's settings.

## Do not host the full version

The server listens on 127.0.0.1 and refuses other host names. Do not open it with a tunnel or a proxy, because it has:

- **No login.** Every visitor could break the shop, start over and approve fixes.
- **One shop for everybody.** Visitors would change it for each other.
- **No limits.** Every investigation can use your AI account, and every call your Voqalize credits.

Hosting it would first need a login, a separate shop for each visitor, limits on AI use and calls, and a notice about what Voqalize stores (see "Privacy" in the [README](../README.md)).
