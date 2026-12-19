# Manage Pi extensions

Go to **Settings → Extension library → Installed extensions** and open a package’s **Installation details**.

- **Check installation** checks whether the package’s Docker artifact exists and belongs to this deployment. It does not load the extension or test its compatibility.
- **Reinstall** appears when the artifact is missing. It fetches the original npm version or Git commit, checks the saved resolution and integrity when available, and preserves chat and agent selections, filters, and configuration. Start a new turn after it finishes. If the original source is unavailable, restore its artifact from backup or install and select a replacement.
- **Update or change version** opens **Discover packages** with the source prefilled. Review the source before installing. This creates a separate installation; select that version in each chat or agent you want to update.
- **Remove from library** hides a package from new selections. It does not delete the Docker volume or disable the package in existing chats or agents. Deselect it in those chats or agents to stop loading it.

Only install packages you trust. Extensions execute in the agent environment and may have the same access as the agent to projects, tools and any configuration you supply. A reinstall uses the original installation’s script policy.
