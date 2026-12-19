<template>
  <section class="backup-pane" aria-label="Backups">
    <SettingsPageHeader
      title="Backups"
      description="Encrypted full-instance snapshots, ready when you need them."
    >
      <template #actions>
        <button
          v-if="overview && operational && !hasRecipient && !busy && !restoring"
          type="button"
          class="btn btn--primary"
          @click="openKeyDialog(true)"
        >
          Set up backups
        </button>
        <button
          v-else
          type="button"
          class="btn btn--primary"
          :disabled="!canStartBackup"
          @click="startBackup()"
        >
          <span class="material-icons" aria-hidden="true">download</span>
          {{ starting ? 'Starting…' : busy ? 'Backing up…' : 'Back up now' }}
        </button>
      </template>
    </SettingsPageHeader>

    <p v-if="!overview && !statusError" class="caption muted" role="status">Loading backup status…</p>
    <div v-if="statusError" class="settings-state settings-state--error backup-callout" role="alert">
      <p>{{ statusError }}</p>
      <button type="button" class="btn btn--sm btn--outline" :disabled="loading" @click="load">Retry status check</button>
    </div>

    <!-- Reconnecting overlay banner during in-UI restore -->
    <div v-if="restoring" class="backup-progress-card" role="status" aria-live="polite">
      <div class="backup-progress-card__head">
        <span class="backup-dot backup-dot--pulse" aria-hidden="true" />
        <strong>Restoring instance &amp; restarting Denkzeug…</strong>
        <span class="caption mono muted">{{ elapsedLabel(restoreElapsed) }}</span>
      </div>
      <p class="caption muted">{{ restoreBannerDetail }}</p>
      <div class="backup-progress-track" aria-hidden="true">
        <div class="backup-progress-track__bar backup-progress-track__bar--indeterminate" />
      </div>
    </div>

    <p v-if="restoreReconnectError || (!restoring && !restoreNeedsRecovery && overview?.restore?.status === 'failed')" class="settings-state settings-state--error backup-callout" role="alert">
      {{ restoreReconnectError || overview.restore.message || 'Restore did not complete.' }}
    </p>

    <template v-if="overview && !restoring && !restoreReconnectError">
      <!-- Live 4-stage backup progress card -->
      <div v-if="busy" class="backup-progress-card" role="status" aria-live="polite">
        <div class="backup-progress-card__head">
          <span class="backup-dot backup-dot--pulse" aria-hidden="true" />
          <strong>Creating encrypted backup…</strong>
          <span class="caption mono muted">{{ progressPercent }}% · {{ elapsedLabel(jobElapsed) }}</span>
        </div>
        <p class="caption muted">{{ activePhaseDetail }}</p>
        <div class="backup-progress-track" aria-hidden="true">
          <div class="backup-progress-track__bar" :style="{ width: `${progressPercent}%` }" />
        </div>
        <div v-if="liveProgressLine" class="backup-progress-live">
          <span class="backup-progress-live__detail">{{ liveProgressLine }}</span>
          <span v-if="liveProgressMetric" class="caption mono muted">{{ liveProgressMetric }}</span>
        </div>
        <ol class="backup-steps">
          <li v-for="step in progressSteps" :key="step.key" class="backup-step" :class="`backup-step--${step.state}`">
            <span class="backup-step__icon" aria-hidden="true">
              <span v-if="step.state === 'done'" class="material-icons">check</span>
              <span v-else-if="step.state === 'active'" class="backup-step__dot" />
            </span>
            <span class="backup-step__label">{{ step.label }}</span>
            <span class="backup-step__status caption mono">{{ step.statusText }}</span>
          </li>
        </ol>
      </div>

      <!-- Unavailable or recovery-required alert -->
      <div
        v-else-if="!operational"
        class="settings-state backup-callout"
        :class="phase === 'recovery-required' ? 'settings-state--error' : 'settings-state--warning'"
        role="status"
      >
        <div>
          <strong>{{ restoreNeedsRecovery ? 'Restore recovery required' : phase === 'recovery-required' ? 'Backup recovery required' : 'Backups unavailable' }}</strong>
          <p>
            {{ restoreNeedsRecovery ? overview.restore.message
              : phase === 'recovery-required'
                ? 'An interrupted backup left a maintenance hold active. Check the backup service logs before resuming.'
                : 'The Compose backup service is not connected yet. Start the backup service in your stack to enable snapshots.' }}
          </p>
        </div>
        <button type="button" class="btn btn--sm btn--outline" :disabled="loading" @click="load">Check again</button>
      </div>

      <!-- First-run clean empty state (service connected, no recovery key yet) -->
      <div v-else-if="!hasRecipient && !backups.length" class="backup-empty">
        <div class="backup-empty__icon" aria-hidden="true">
          <span class="material-icons">cloud_done</span>
        </div>
        <h2>Protect this Denkzeug instance</h2>
        <p class="muted">
          Generate a recovery key in one click and turn on encrypted daily snapshots of your chats, workflows, and files.
        </p>
        <div class="backup-empty__actions">
          <button type="button" class="btn btn--primary" @click="openKeyDialog(true)">Set up backups</button>
          <button type="button" class="btn btn--outline" @click="openRestoreUploadDialog">Restore from file…</button>
        </div>
        <p class="backup-reassurance caption">
          <span class="material-icons" aria-hidden="true">verified_user</span>
          Backup service connected<template v-if="overview.storage?.free_bytes"> · {{ formatBytes(overview.storage.free_bytes) }} available</template>
        </p>
      </div>

      <!-- Ready / Protected View -->
      <template v-else>
        <!-- Protection status strip -->
        <div class="backup-status-strip" role="status">
          <div class="backup-status-strip__icon" :class="statusIconClass" aria-hidden="true">
            <span class="material-icons">{{ statusIcon }}</span>
          </div>
          <div class="backup-status-strip__copy">
            <strong>{{ statusHeading }}</strong>
            <p class="caption muted">{{ statusSubline }}</p>
          </div>
          <span v-if="latestBackup && job?.status !== 'failed'" class="backup-pill backup-pill--ok">
            <span class="backup-pill__dot" aria-hidden="true" />
            Verified
          </span>
          <span v-else-if="job?.status === 'failed'" class="backup-pill backup-pill--bad">
            Last run failed
          </span>
        </div>

        <p v-if="actionError" class="settings-state settings-state--error backup-callout" role="alert">{{ actionError }}</p>
        <p v-if="job?.status === 'failed' && job.message && !actionError" class="settings-state settings-state--error backup-callout" role="alert">
          {{ job.message }}
        </p>
        <p v-if="overview.restore?.status === 'completed' && overview.restore?.message" class="settings-state backup-callout backup-callout--ok" role="status">
          {{ overview.restore.message }}
        </p>

        <!-- Section 1: Saved backups -->
        <section id="backups-saved" class="backup-section" aria-labelledby="backups-saved-title">
          <div class="backup-section__head">
            <h2 id="backups-saved-title" class="setting__group-title">Saved backups</h2>
            <div class="backup-section__meta">
              <span class="caption muted">
                {{ backups.length }} of {{ config.retention_count }} kept
                <template v-if="overview.storage?.used_bytes"> · {{ formatBytes(overview.storage.used_bytes) }} used</template>
              </span>
              <button
                type="button"
                class="btn btn--sm btn--outline"
                :disabled="busy || restoring"
                @click="openRestoreUploadDialog"
              >
                Restore from file…
              </button>
            </div>
          </div>

          <div v-if="!backups.length" class="backup-list-empty">
            <p class="muted">No backups saved yet. Click <strong>Back up now</strong> to create your first encrypted snapshot.</p>
          </div>

          <div v-else class="backup-table" role="region" aria-label="Saved backups">
            <div class="backup-table__head caption muted" aria-hidden="true">
              <span>Created</span>
              <span>Trigger</span>
              <span>Size</span>
              <span>Encryption</span>
              <span class="backup-table__actions-col" />
            </div>

            <div
              v-for="(item, index) in backups"
              :key="item.id"
              class="backup-row"
              :class="{ 'backup-row--latest': index === 0 }"
            >
              <div class="backup-row__created">
                <div class="backup-row__date-line">
                  <strong>{{ formatDate(item.created_at) }}</strong>
                  <span v-if="index === 0" class="backup-badge">Latest</span>
                </div>
                <span class="caption mono muted">
                  {{ item.release || 'dev' }} · {{ item.id.slice(0, 8) }}
                </span>
              </div>

              <div class="backup-row__trigger caption muted">
                {{ item.trigger === 'scheduled' ? 'Scheduled' : 'Manual' }}
              </div>

              <div class="backup-row__size mono">
                {{ formatBytes(item.bytes) }}
              </div>

              <div class="backup-row__key caption mono muted">
                <span class="material-icons backup-lock" aria-hidden="true">lock</span>
                {{ formatShortKey(item.recipient || config.recipient) || 'age1…' }}
              </div>

              <div class="backup-row__actions">
                <a
                  v-if="!isNative"
                  class="btn btn--sm btn--outline backup-row__download"
                  :href="backupDownloadPath(item.id)"
                >
                  Download
                </a>
                <button
                  v-else
                  type="button"
                  class="btn btn--sm btn--outline backup-row__download"
                  :disabled="downloadingId === item.id"
                  @click="downloadArchive(item.id)"
                >
                  {{ downloadingId === item.id ? 'Saving…' : 'Download' }}
                </button>
                <SettingsActionsMenu :label="`Actions for backup ${item.id.slice(0, 8)}`">
                  <q-item v-if="!isNative" clickable v-close-popup role="menuitem" tag="a" :href="backupDownloadPath(item.id)">
                    <q-item-section>Download encrypted archive</q-item-section>
                  </q-item>
                  <q-item v-else clickable v-close-popup role="menuitem" @click="downloadArchive(item.id)">
                    <q-item-section>Download encrypted archive</q-item-section>
                  </q-item>
                  <q-item clickable v-close-popup role="menuitem" @click="openRestoreSavedDialog(item)">
                    <q-item-section>Restore this backup…</q-item-section>
                  </q-item>
                  <q-item v-if="item.sha256" clickable v-close-popup role="menuitem" @click="copyChecksum(item)">
                    <q-item-section>Copy SHA-256 checksum</q-item-section>
                  </q-item>
                  <q-item clickable v-close-popup role="menuitem" class="text-danger" @click="confirmDelete(item)">
                    <q-item-section>Delete backup</q-item-section>
                  </q-item>
                </SettingsActionsMenu>
              </div>
            </div>
          </div>
        </section>

        <!-- Section 2: Schedule & encryption -->
        <section id="backups-schedule" class="backup-section" aria-labelledby="backups-schedule-title">
          <div class="backup-section__head">
            <div>
              <h2 id="backups-schedule-title" class="setting__group-title">Schedule &amp; encryption</h2>
              <p class="caption muted">Runs inside the dedicated backup service — no host setup or manual CLI.</p>
            </div>
          </div>

          <div class="backup-rows">
            <!-- Automatic backups -->
            <div class="backup-setting-row">
              <div class="backup-setting-row__copy">
                <div class="backup-setting-row__title">
                  <span class="material-icons" aria-hidden="true">schedule</span>
                  <strong>Automatic backups</strong>
                </div>
                <p class="caption muted">{{ scheduleSummary }}</p>
              </div>
              <div class="backup-setting-row__controls">
                <button type="button" class="btn btn--sm btn--outline" :disabled="savingConfig" @click="openScheduleDialog">
                  Edit
                </button>
                <label class="backup-switch" :aria-label="config.schedule_enabled ? 'Disable automatic backups' : 'Enable automatic backups'">
                  <input
                    type="checkbox"
                    :checked="config.schedule_enabled"
                    :disabled="savingConfig || !hasRecipient"
                    @change="toggleSchedule($event.target.checked)"
                  />
                  <span class="backup-switch__track" />
                </label>
              </div>
            </div>

            <!-- Recovery key -->
            <div class="backup-setting-row">
              <div class="backup-setting-row__copy">
                <div class="backup-setting-row__title">
                  <span class="material-icons" aria-hidden="true">vpn_key</span>
                  <strong>Recovery key</strong>
                </div>
                <p v-if="hasRecipient" class="caption muted">
                  Public key saved (<code class="mono">{{ formatShortKey(config.recipient) }}</code>) · Private key never stored on server
                </p>
                <p v-else class="caption muted">No recovery key configured yet.</p>
              </div>
              <div class="backup-setting-row__controls">
                <button type="button" class="btn btn--sm btn--outline" @click="openKeyDialog(false)">
                  {{ hasRecipient ? 'Change' : 'Set up' }}
                </button>
              </div>
            </div>

            <!-- Storage & size check -->
            <div class="backup-setting-row">
              <div class="backup-setting-row__copy">
                <div class="backup-setting-row__title">
                  <span class="material-icons" aria-hidden="true">storage</span>
                  <strong>Storage</strong>
                </div>
                <p class="caption muted">
                  Archive volume
                  <template v-if="overview.storage?.free_bytes != null"> · {{ formatBytes(overview.storage.free_bytes) }} free</template>
                  · Download a copy off-server regularly
                </p>
              </div>
              <div class="backup-setting-row__controls">
                <button type="button" class="btn btn--sm btn--outline" :disabled="estimating || busy" @click="measure">
                  {{ estimating ? 'Checking…' : 'Check size' }}
                </button>
              </div>
            </div>
          </div>

          <p v-if="estimateError" class="settings-state settings-state--error backup-callout" role="alert">{{ estimateError }}</p>
          <div v-if="capacity" class="backup-estimate-detail">
            <div role="status">
              <div class="backup-estimate-detail__head">
                <strong>Backup space check</strong>
                <span class="caption" :class="capacity.fits ? 'text-ok' : 'text-danger'">
                  {{ capacity.fits ? 'Enough free space' : 'Not enough free space' }}
                </span>
              </div>
              <dl class="backup-space-list caption">
                <div v-for="row in capacityVolumes" :key="row.label">
                  <dt>{{ row.label }}</dt>
                  <dd>
                    {{ formatBytes(row.required) }} needed · {{ formatBytes(row.available) }} free
                    <span v-if="row.shortfall" class="backup-space-list__shortfall text-danger">
                      Short by {{ formatBytes(row.shortfall) }}
                    </span>
                  </dd>
                </div>
              </dl>
              <p class="caption muted">
                The temporary snapshot and encrypted archive both use disk space while the backup runs.
                <template v-if="!capacity.fits"> This estimate assumes little or no compression savings.</template>
                <template v-if="!capacity.fits && !canOverrideEstimate"> Free up space and check again.</template>
              </p>
              <strong class="caption">Data to back up: {{ formatBytes(capacity.estimated_bytes) }}</strong>
              <ul class="backup-dataset-list caption muted">
                <li v-for="ds in capacity.datasets" :key="ds.name">
                  <span>{{ datasetLabel(ds.name) }}</span>
                  <span class="mono">{{ formatBytes(ds.bytes) }}</span>
                </li>
              </ul>
            </div>
            <button
              v-if="canOverrideEstimate"
              type="button"
              class="btn btn--sm btn--outline backup-estimate-detail__override"
              :disabled="!canStartBackup || estimating"
              @click="confirmSpaceOverride"
            >
              Try backup anyway…
            </button>
          </div>
        </section>

        <!-- Section 3: Progressive disclosure for Restore details & Included volumes -->
        <section id="backups-restore" class="backup-disclosures" aria-label="Recovery and details">
          <SettingsDisclosure title="Restore on a new server (CLI)" meta="Offline recovery command &amp; runbook">
            <p class="caption muted">
              You can restore any saved backup or uploaded <code>.tar.gz.age</code> file directly in this screen.
              If you are recovering onto a brand-new server without a running UI, decrypt with your saved recovery key and run the offline verifier:
            </p>
            <pre class="backup-code mono">age --decrypt -i denkzeug-recovery-key.txt denkzeug-&lt;id&gt;.tar.gz.age | tar -xzf -
sudo python3 -m scripts.backup_restore verify ./&lt;id&gt;</pre>
            <p class="caption">
              <a href="https://github.com/StromFLIX/denkzeug/blob/main/docs/backups.md" target="_blank" rel="noopener noreferrer">
                Read the full backup and recovery guide
              </a>
            </p>
          </SettingsDisclosure>

          <SettingsDisclosure title="What is included" meta="8 core volumes · chats, workflows, Postgres, MaxIO, gateway">
            <ul class="backup-included-list caption muted">
              <li v-for="(label, key) in datasetNames" :key="key">
                <strong>{{ label }}</strong> <span class="mono">({{ key }})</span>
              </li>
            </ul>
          </SettingsDisclosure>
        </section>
      </template>
    </template>

    <!-- =================================================================== -->
    <!-- DIALOG 1: Zero-friction Recovery Key Setup                          -->
    <!-- =================================================================== -->
    <q-dialog v-model="keyDialogOpen" persistent no-shake>
      <div class="backup-dialog" role="dialog" aria-labelledby="backup-key-dialog-title">
        <header class="backup-dialog__head">
          <div>
            <h2 id="backup-key-dialog-title">{{ hasRecipient ? 'Change recovery key' : 'Set up recovery key' }}</h2>
            <p class="caption muted">Backups are encrypted before leaving the backup service.</p>
          </div>
          <button type="button" class="btn btn--icon" aria-label="Close recovery key dialog" :disabled="savingKey" @click="closeKeyDialog">
            <span class="material-icons" aria-hidden="true">close</span>
          </button>
        </header>

        <div class="backup-dialog__body">
          <div class="backup-segmented" role="tablist" aria-label="Key setup method">
            <button
              type="button"
              role="tab"
              :aria-selected="keyMode === 'generate'"
              class="backup-segmented__btn"
              :class="{ 'is-active': keyMode === 'generate' }"
              @click="selectKeyMode('generate')"
            >
              Generate key in browser
            </button>
            <button
              type="button"
              role="tab"
              :aria-selected="keyMode === 'paste'"
              class="backup-segmented__btn"
              :class="{ 'is-active': keyMode === 'paste' }"
              @click="selectKeyMode('paste')"
            >
              Paste existing age1… key
            </button>
          </div>

          <template v-if="keyMode === 'generate' && generatedKey">
            <div class="backup-key-header">
              <strong>Your recovery key</strong>
              <span class="backup-pill backup-pill--ok">
                <span class="material-icons" aria-hidden="true">lock</span>
                Browser-only
              </span>
            </div>

            <div class="backup-key-box mono">
              <div class="caption muted"># public: {{ generatedKey.publicKey }}</div>
              <div class="backup-key-secret">{{ generatedKey.secretKey }}</div>
              <p class="caption muted backup-key-note">
                Save this in your password manager. Denkzeug only stores the public key.
              </p>
            </div>

            <div class="backup-key-actions">
              <button type="button" class="btn btn--outline backup-key-actions__primary" @click="downloadRecoveryKey">
                <span class="material-icons" aria-hidden="true">download</span>
                Download key (.txt)
              </button>
              <button type="button" class="btn btn--outline" @click="copyRecoveryKey">
                <span class="material-icons" aria-hidden="true">content_copy</span>
                {{ keyCopied ? 'Copied!' : 'Copy secret key' }}
              </button>
            </div>

            <p v-if="keyDownloaded" class="backup-delight-ok caption" role="status">
              <span class="material-icons" aria-hidden="true">check</span>
              denkzeug-recovery-key.txt downloaded — safe to continue
            </p>

            <label class="backup-check">
              <input v-model="keyConfirmed" type="checkbox" />
              <span>I saved this recovery key somewhere off this server.</span>
            </label>
          </template>

          <template v-else>
            <div class="backup-field">
              <label for="backup-manual-recipient">age public key</label>
              <input
                id="backup-manual-recipient"
                v-model.trim="manualRecipient"
                class="field mono"
                type="text"
                placeholder="age1…"
                autocomplete="off"
                autocapitalize="off"
                autocorrect="off"
                spellcheck="false"
                :aria-invalid="manualRecipient && !isValidAgeRecipient(manualRecipient) ? 'true' : undefined"
              />
              <p v-if="manualRecipient && !isValidAgeRecipient(manualRecipient)" class="caption text-danger">
                Enter a native age public key starting with <code>age1</code> (not a private key).
              </p>
              <p v-else class="caption muted">
                Only the matching private key can decrypt archives. Never paste a private key here.
              </p>
            </div>
          </template>

          <div v-if="firstRunSetup" class="backup-schedule-inline">
            <div>
              <strong>Automatic daily backups at 03:00</strong>
              <p class="caption muted">Keep last 7 encrypted snapshots ({{ browserTimezone }})</p>
            </div>
            <label class="backup-switch" aria-label="Enable daily backups">
              <input v-model="setupAutoSchedule" type="checkbox" />
              <span class="backup-switch__track" />
            </label>
          </div>

          <p v-if="keyError" class="settings-state settings-state--error" role="alert">{{ keyError }}</p>
        </div>

        <footer class="backup-dialog__foot">
          <button type="button" class="btn btn--outline" :disabled="savingKey" @click="closeKeyDialog">Cancel</button>
          <button type="button" class="btn btn--primary" :disabled="!canSaveKey || savingKey" @click="saveKey">
            {{ savingKey ? 'Saving…' : firstRunSetup ? 'Save & back up' : 'Save recovery key' }}
          </button>
        </footer>
      </div>
    </q-dialog>

    <!-- =================================================================== -->
    <!-- DIALOG 2: Automatic Schedule & Retention                            -->
    <!-- =================================================================== -->
    <q-dialog v-model="scheduleDialogOpen" persistent no-shake>
      <div class="backup-dialog backup-dialog--narrow" role="dialog" aria-labelledby="backup-schedule-dialog-title">
        <header class="backup-dialog__head">
          <div>
            <h2 id="backup-schedule-dialog-title">Automatic backup schedule</h2>
            <p class="caption muted">Choose when snapshots run and how many to keep.</p>
          </div>
          <button type="button" class="btn btn--icon" aria-label="Close schedule dialog" :disabled="savingConfig" @click="scheduleDialogOpen = false">
            <span class="material-icons" aria-hidden="true">close</span>
          </button>
        </header>

        <div class="backup-dialog__body">
          <div class="backup-field">
            <label for="sched-freq">Frequency</label>
            <select id="sched-freq" v-model="schedDraft.schedule_frequency" class="field">
              <option value="daily">Daily</option>
              <option value="weekly">Weekly</option>
            </select>
          </div>

          <div v-if="schedDraft.schedule_frequency === 'weekly'" class="backup-field">
            <label for="sched-day">Day of week</label>
            <select id="sched-day" v-model.number="schedDraft.schedule_weekday" class="field">
              <option v-for="(name, idx) in weekdays" :key="name" :value="idx">{{ name }}</option>
            </select>
          </div>

          <div class="backup-field-grid">
            <div class="backup-field">
              <label for="sched-time">Time</label>
              <input id="sched-time" v-model="schedTime" class="field mono" type="time" required />
            </div>
            <div class="backup-field">
              <label for="sched-keep">Keep latest</label>
              <input id="sched-keep" v-model.number="schedDraft.retention_count" class="field mono" type="number" min="1" max="90" required />
            </div>
          </div>

          <div class="backup-field">
            <label for="sched-tz">Timezone (IANA)</label>
            <input id="sched-tz" v-model.trim="schedDraft.schedule_timezone" class="field mono" type="text" placeholder="Europe/Zurich" required />
          </div>

          <label class="backup-check">
            <input v-model="schedDraft.schedule_enabled" type="checkbox" />
            <span>Enable automatic scheduled backups</span>
          </label>

          <p v-if="scheduleError" class="settings-state settings-state--error" role="alert">{{ scheduleError }}</p>
        </div>

        <footer class="backup-dialog__foot">
          <button type="button" class="btn btn--outline" :disabled="savingConfig" @click="scheduleDialogOpen = false">Cancel</button>
          <button type="button" class="btn btn--primary" :disabled="savingConfig" @click="saveSchedule">
            {{ savingConfig ? 'Saving…' : 'Save schedule' }}
          </button>
        </footer>
      </div>
    </q-dialog>

    <!-- =================================================================== -->
    <!-- DIALOG 3: Safe In-UI Restore (Saved archive OR Uploaded file)       -->
    <!-- =================================================================== -->
    <q-dialog v-model="restoreDialogOpen" persistent no-shake>
      <div class="backup-dialog" role="dialog" aria-labelledby="backup-restore-dialog-title">
        <header class="backup-dialog__head">
          <div>
            <h2 id="backup-restore-dialog-title">Restore from backup</h2>
            <p class="caption muted">
              {{
                restoreTarget
                  ? `Snapshot ${restoreTarget.id.slice(0, 8)} · ${formatDate(restoreTarget.created_at)}`
                  : 'Upload an encrypted .tar.gz.age Denkzeug backup archive.'
              }}
            </p>
          </div>
          <button type="button" class="btn btn--icon" aria-label="Close restore dialog" :disabled="restoreBusy" @click="closeRestoreDialog">
            <span class="material-icons" aria-hidden="true">close</span>
          </button>
        </header>

        <div class="backup-dialog__body">
          <!-- File picker when restoring from uploaded archive -->
          <div v-if="!restoreTarget" class="backup-field">
            <label for="restore-archive-file">Encrypted backup archive (.tar.gz.age)</label>
            <input
              id="restore-archive-file"
              type="file"
              accept=".age,.gz"
              class="field"
              :disabled="restoreBusy"
              @change="onRestoreArchivePicked"
            />
            <p v-if="restoreFile" class="caption muted mono">
              {{ restoreFile.name }} ({{ formatBytes(restoreFile.size) }})
            </p>
          </div>

          <!-- Recovery key input (paste or load .txt key file) -->
          <div class="backup-field">
            <div class="backup-key-header">
              <label for="restore-secret-key">Recovery key</label>
              <label class="backup-file-link caption">
                Load key file (.txt)
                <input type="file" accept=".txt,.key,text/plain" hidden @change="onRestoreKeyFilePicked" />
              </label>
            </div>
            <textarea
              id="restore-secret-key"
              v-model="restoreSecretKey"
              class="field mono"
              rows="2"
              placeholder="AGE-SECRET-KEY-1…"
              autocomplete="off"
              autocapitalize="off"
              autocorrect="off"
              spellcheck="false"
              :disabled="restoreBusy"
            />
            <p class="caption muted">
              Used once in memory to decrypt and verify the archive. Never stored on the server.
            </p>
          </div>

          <!-- Upload / verification progress (proxy-safe for multi-GB archives) -->
          <div v-if="restoreStageText" class="backup-verify-progress" role="status" aria-live="polite">
            <div class="backup-verify-progress__head">
              <span class="backup-dot backup-dot--pulse" aria-hidden="true" />
              <span class="caption">{{ restoreStageText }}</span>
              <span v-if="restoreUploadTotal > 0" class="caption mono muted">
                {{ Math.round((restoreUploadSent / restoreUploadTotal) * 100) }}%
              </span>
            </div>
            <div class="backup-progress-track" aria-hidden="true">
              <div
                v-if="restoreUploadTotal > 0"
                class="backup-progress-track__bar"
                :style="{ width: `${Math.min(100, (restoreUploadSent / restoreUploadTotal) * 100)}%` }"
              />
              <div v-else class="backup-progress-track__bar backup-progress-track__bar--indeterminate" />
            </div>
          </div>

          <!-- Step 1: Online verification result -->
          <div v-if="restorePreview" class="backup-verify-card">
            <div class="backup-verify-card__head">
              <span class="material-icons text-ok" aria-hidden="true">verified</span>
              <strong>Archive verified — ready to restore</strong>
            </div>
            <dl class="backup-verify-meta caption">
              <div><dt>Backup ID</dt><dd class="mono">{{ restorePreview.id.slice(0, 12) }}</dd></div>
              <div><dt>Release</dt><dd class="mono">{{ restorePreview.release }}</dd></div>
              <div><dt>Data size</dt><dd class="mono">{{ formatBytes(restorePreview.bytes) }}</dd></div>
              <div><dt>Volumes</dt><dd>{{ restorePreview.datasets.length }} verified</dd></div>
            </dl>
            <p v-if="!restorePreview.same_environment" class="caption text-danger">
              Note: Backup is from environment <strong>{{ restorePreview.environment }}</strong>.
            </p>
            <p v-if="restorePreview.safety_snapshot_fits === false" class="caption text-danger">
              Low disk space for a pre-restore safety snapshot
              <template v-if="restorePreview.staging_free_bytes != null && restorePreview.safety_needed_bytes != null">
                ({{ formatBytes(restorePreview.staging_free_bytes) }} free, need {{ formatBytes(restorePreview.safety_needed_bytes) }})
              </template>.
              Free disk space or allow skipping the safety snapshot below.
            </p>
          </div>

          <!-- Step 2: Explicit confirmation once verified -->
          <template v-if="restorePreview">
            <label class="backup-check">
              <input v-model="restorePauseSchedules" type="checkbox" :disabled="restoreBusy" />
              <span>Pause scheduled workflows after restore until I review them</span>
            </label>

            <label v-if="restorePreview.safety_snapshot_fits === false" class="backup-check">
              <input v-model="restoreSkipSafety" type="checkbox" :disabled="restoreBusy" />
              <span>Skip pre-restore safety snapshot (required when disk headroom is low)</span>
            </label>

            <div class="backup-field">
              <label for="restore-confirm">Type <code>RESTORE</code> to replace this instance’s data</label>
              <input
                id="restore-confirm"
                v-model.trim="restoreConfirmation"
                class="field mono"
                type="text"
                autocomplete="off"
                autocapitalize="characters"
                spellcheck="false"
                :disabled="restoreBusy"
              />
              <p class="caption muted">
                {{
                  restoreSkipSafety
                    ? 'Safety snapshot skipped — make sure you have a copy of your archive. Denkzeug restarts for ~30–60 seconds.'
                    : 'An automatic safety snapshot is taken before copying. Denkzeug restarts for ~30–60 seconds.'
                }}
              </p>
            </div>
          </template>

          <p v-if="restoreError" class="settings-state settings-state--error" role="alert">{{ restoreError }}</p>
        </div>

        <footer class="backup-dialog__foot">
          <button type="button" class="btn btn--outline" :disabled="restoreBusy" @click="closeRestoreDialog">Cancel</button>
          <button
            v-if="!restorePreview"
            type="button"
            class="btn btn--primary"
            :disabled="!canVerifyRestore || restoreBusy"
            @click="verifyRestore"
          >
            {{ restoreBusy ? 'Verifying…' : 'Verify backup' }}
          </button>
          <button
            v-else
            type="button"
            class="btn btn--danger"
            :disabled="restoreConfirmation !== 'RESTORE' || restoreBusy || (restorePreview.safety_snapshot_fits === false && !restoreSkipSafety)"
            @click="applyRestore"
          >
            {{ restoreBusy ? 'Starting restore…' : 'Restore instance' }}
          </button>
        </footer>
      </div>
    </q-dialog>
  </section>
</template>

<script setup>
import { computed, onBeforeUnmount, onMounted, reactive, ref } from 'vue'
import { useQuasar } from 'quasar'
import { api, backupDownloadPath, isNative } from '../../api.js'
import {
  extractAgeSecretKey,
  formatShortKey,
  generateAgeKeypair,
  isValidAgeRecipient
} from '../../age-keygen.js'
import { saveDownload } from '../../file-download.js'
import SettingsActionsMenu from './SettingsActionsMenu.vue'
import SettingsDisclosure from './SettingsDisclosure.vue'
import SettingsPageHeader from './SettingsPageHeader.vue'

const $q = useQuasar()

const datasetNames = {
  'backend-data': 'Settings, chats, and application database',
  'postgres-data': 'Workflow engine and run history',
  'maxio-data': 'Workspace files and attachments',
  'agentgateway-data': 'Model gateway and credentials',
  workflows: 'Workflow definitions',
  artifacts: 'Workflow artifacts',
  projects: 'Projects and git worktrees',
  'chat-sessions': 'Native chat sessions'
}
const weekdays = ['Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday', 'Sunday']
const runningStatuses = new Set(['queued', 'draining', 'capturing', 'packaging'])
const browserTimezone = (() => {
  try {
    return Intl.DateTimeFormat().resolvedOptions().timeZone || 'UTC'
  } catch {
    return 'UTC'
  }
})()

const dateFmt = new Intl.DateTimeFormat(undefined, { dateStyle: 'medium', timeStyle: 'short' })
const timeUnits = ['B', 'KiB', 'MiB', 'GiB', 'TiB']

function formatBytes (bytes) {
  if (!Number.isFinite(bytes) || bytes < 0) return '0 B'
  const unit = bytes > 0 ? Math.min(Math.floor(Math.log2(bytes) / 10), timeUnits.length - 1) : 0
  return `${(bytes / 1024 ** unit).toLocaleString(undefined, { maximumFractionDigits: 1 })} ${timeUnits[unit]}`
}

function formatDate (epochSeconds) {
  if (!Number.isFinite(epochSeconds)) return '—'
  return dateFmt.format(new Date(epochSeconds * 1000))
}

function formatRelative (epochSeconds) {
  if (!Number.isFinite(epochSeconds)) return ''
  const diffSec = Math.max(0, Math.round(Date.now() / 1000 - epochSeconds))
  if (diffSec < 60) return 'just now'
  const mins = Math.round(diffSec / 60)
  if (mins < 60) return `${mins} min ago`
  const hrs = Math.round(mins / 60)
  if (hrs < 36) return `${hrs} hour${hrs === 1 ? '' : 's'} ago`
  const days = Math.round(hrs / 24)
  return `${days} day${days === 1 ? '' : 's'} ago`
}

function elapsedLabel (seconds) {
  const s = Math.max(0, Math.floor(seconds || 0))
  const m = Math.floor(s / 60)
  const r = s % 60
  return `${String(m).padStart(2, '0')}:${String(r).padStart(2, '0')} elapsed`
}

function datasetLabel (name) {
  return datasetNames[name] || name
}

// Core state
const lifetime = new AbortController()
const overview = ref(null)
const loading = ref(false)
const statusError = ref('')
const actionError = ref('')
const starting = ref(false)
const downloadingId = ref('')
const capacity = ref(null)
const estimating = ref(false)
const estimateError = ref('')
const savingConfig = ref(false)
const nowTick = ref(Date.now() / 1000)

// Key setup dialog
const keyDialogOpen = ref(false)
const firstRunSetup = ref(false)
const keyMode = ref('generate')
const generatedKey = ref(null)
const keyDownloaded = ref(false)
const keyCopied = ref(false)
const keyConfirmed = ref(false)
const manualRecipient = ref('')
const setupAutoSchedule = ref(true)
const savingKey = ref(false)
const keyError = ref('')

// Schedule dialog
const scheduleDialogOpen = ref(false)
const scheduleError = ref('')
const schedDraft = reactive({
  schedule_enabled: true,
  schedule_frequency: 'daily',
  schedule_weekday: 0,
  schedule_timezone: browserTimezone,
  retention_count: 7
})
const schedTime = ref('03:00')

// Restore dialog + reconnection state
const restoreDialogOpen = ref(false)
const restoreTarget = ref(null) // SavedBackup or null (file upload)
const restoreFile = ref(null)
const restoreUploadId = ref('')
const restoreUploadSent = ref(0)
const restoreUploadTotal = ref(0)
const restoreStageText = ref('')
const restoreSecretKey = ref('')
const restorePreview = ref(null)
const restoreConfirmation = ref('')
const restorePauseSchedules = ref(true)
const restoreSkipSafety = ref(false)
const restoreBusy = ref(false)
const restoreError = ref('')
const restoring = ref(false)
const restoreReconnectError = ref('')
const restoreStartedAt = ref(0)
const restoreBannerDetail = ref('Services are stopping to take a safety snapshot, restore volumes, and restart. This page will reconnect automatically.')

const config = computed(() => overview.value?.config ?? {
  recipient: '',
  schedule_enabled: false,
  schedule_frequency: 'daily',
  schedule_hour: 3,
  schedule_minute: 0,
  schedule_weekday: 0,
  schedule_timezone: browserTimezone,
  retention_count: 7
})
const backups = computed(() => overview.value?.backups ?? [])
const latestBackup = computed(() => backups.value[0] ?? null)
const hasRecipient = computed(() => isValidAgeRecipient(config.value.recipient))
const job = computed(() => overview.value?.job ?? null)

const restoreNeedsRecovery = computed(() => overview.value?.restore?.stage === 'recovery_required')
const phase = computed(() => {
  if (restoreNeedsRecovery.value || overview.value?.phase === 'recovery-required') return 'recovery-required'
  if (!overview.value?.available) return 'unavailable'
  if (overview.value.phase === 'read-only') return 'capturing'
  if (overview.value.phase === 'draining') return 'draining'
  return job.value?.status ?? 'idle'
})
const operational = computed(() => Boolean(overview.value?.available) && phase.value !== 'recovery-required')
const busy = computed(() => runningStatuses.has(phase.value))
const canStartBackup = computed(() => operational.value && hasRecipient.value && !busy.value && !starting.value && !restoring.value)

const jobElapsed = computed(() => job.value?.created_at ? nowTick.value - job.value.created_at : 0)
const restoreElapsed = computed(() => restoreStartedAt.value ? nowTick.value - restoreStartedAt.value : 0)

const liveProgress = computed(() => {
  const p = overview.value?.progress
  if (!p) return null
  if (p.job_id && job.value?.id && p.job_id !== job.value.id) return null
  return p
})

const progressPercent = computed(() => {
  const p = liveProgress.value
  if (phase.value === 'queued') return 4
  if (phase.value === 'draining') return 8
  if (phase.value === 'capturing') {
    if (p?.operation === 'capture') {
      if (p.stage === 'stopping' && p.total) {
        return Math.round(10 + 5 * Math.min(1, (p.current || 0) / p.total))
      }
      if (p.stage === 'copying' || p.stage === 'hashing') {
        const frac = p.bytes_total > 0
          ? Math.min(1, (p.bytes_done || 0) / p.bytes_total)
          : (p.total > 0 ? Math.min(1, ((p.current || 1) - (p.stage === 'copying' ? 0.5 : 0)) / p.total) : 0.25)
        return Math.round(15 + 43 * frac)
      }
      if (p.stage === 'verifying_pg') return 60
      if (p.stage === 'restarting' && p.total) {
        return Math.round(61 + 4 * Math.min(1, (p.current || 0) / p.total))
      }
    }
    return 18
  }
  if (phase.value === 'packaging') {
    if (p?.operation === 'package' && p.bytes_done != null) {
      // Encrypted tar.gz is typically smaller than uncompressed dataset bytes; use an
      // asymptotic curve once written bytes pass 80% of raw size so the bar never stalls early.
      const est = p.bytes_total > 0 ? p.bytes_total * 0.7 : 0
      const frac = est > 0 ? Math.min(0.95, p.bytes_done / (est + p.bytes_done * 0.15)) : 0.25
      return Math.round(66 + 30 * frac)
    }
    return 68
  }
  return 10
})

const liveProgressLine = computed(() => {
  const p = liveProgress.value
  if (!p?.detail) return ''
  if (phase.value === 'capturing' && p.operation !== 'capture') return ''
  if (phase.value === 'packaging' && p.operation !== 'package') return ''
  if (p.dataset && (p.stage === 'copying' || p.stage === 'hashing')) {
    const verb = p.stage === 'hashing' ? 'Checksumming' : 'Copying'
    const count = p.current && p.total ? ` (${p.current}/${p.total})` : ''
    return `${verb} ${datasetLabel(p.dataset)}${count}`
  }
  return p.detail
})

const liveProgressMetric = computed(() => {
  const p = liveProgress.value
  if (!p) return ''
  if (phase.value === 'capturing' && p.operation === 'capture') {
    if (p.bytes_done != null && p.bytes_total > 0) {
      return `${formatBytes(p.bytes_done)} / ${formatBytes(p.bytes_total)}`
    }
    if (p.current != null && p.total > 0) return `${p.current} / ${p.total}`
  }
  if (phase.value === 'packaging' && p.operation === 'package' && p.bytes_done != null) {
    return `${formatBytes(p.bytes_done)} encrypted`
  }
  return ''
})

const activePhaseDetail = computed(() => ({
  queued: 'Preparing the backup service…',
  draining: 'Waiting for active chats and workflows to finish before sealing volumes.',
  capturing: 'Instance is briefly read-only while volumes are sealed. Chats stay readable.',
  packaging: 'Writes are open again while the verified snapshot is compressed and encrypted with age.'
}[phase.value] ?? 'Creating backup…'))

const progressSteps = computed(() => {
  const order = ['draining', 'capturing', 'packaging', 'done']
  const currentIdx = phase.value === 'queued' ? 0 : Math.max(0, order.indexOf(phase.value))
  const p = liveProgress.value
  const volCount = p?.operation === 'capture' && p.total > 0 && (p.stage === 'copying' || p.stage === 'hashing' || p.stage === 'verifying_pg')
    ? p.total
    : 8
  const labels = [
    { key: 'draining', label: 'Pause writes & drain active work' },
    { key: 'capturing', label: `Seal consistent snapshot (${volCount} volumes)` },
    { key: 'packaging', label: 'Compress & encrypt archive with age' },
    { key: 'done', label: 'Verify & publish' }
  ]
  return labels.map((item, idx) => {
    const state = idx < currentIdx ? 'done' : idx === currentIdx ? 'active' : 'pending'
    let statusText = state === 'done' ? 'Done' : state === 'active' ? 'In progress' : 'Pending'
    if (state === 'active') {
      if (item.key === 'capturing' && p?.operation === 'capture') {
        if ((p.stage === 'copying' || p.stage === 'hashing') && p.current && p.total) {
          statusText = `${p.current} / ${p.total} volumes`
        } else if (p.stage === 'stopping' && p.current && p.total) {
          statusText = `Stopping ${p.current}/${p.total}`
        } else if (p.stage === 'restarting' && p.current && p.total) {
          statusText = `Starting ${p.current}/${p.total}`
        } else if (p.stage === 'verifying_pg') {
          statusText = 'Checking DB'
        }
      } else if (item.key === 'packaging' && p?.operation === 'package' && p.bytes_done != null) {
        statusText = `${formatBytes(p.bytes_done)} written`
      }
    }
    return { ...item, state, statusText }
  })
})

const statusIcon = computed(() => {
  if (job.value?.status === 'failed') return 'error_outline'
  return latestBackup.value ? 'verified_user' : 'shield'
})
const statusIconClass = computed(() => {
  if (job.value?.status === 'failed') return 'backup-status-strip__icon--bad'
  return latestBackup.value ? 'backup-status-strip__icon--ok' : 'backup-status-strip__icon--idle'
})
const statusHeading = computed(() => {
  if (latestBackup.value) return `Protected · Last backup ${formatRelative(latestBackup.value.created_at)}`
  return 'Ready to back up'
})
const statusSubline = computed(() => {
  const parts = []
  if (overview.value?.next_scheduled_at) {
    parts.push(`Next automatic backup ${formatDate(overview.value.next_scheduled_at)}`)
  } else {
    parts.push('Automatic backups paused')
  }
  if (latestBackup.value) {
    parts.push(`Latest archive ${formatBytes(latestBackup.value.bytes)}`)
  }
  return parts.join(' · ')
})

const capacityVolumes = computed(() => {
  if (!capacity.value) return []
  const { scratch, target, shared_filesystem } = capacity.value
  // Match the backend preflight: on a shared filesystem both allocations compete for the same free space.
  const volumes = shared_filesystem
    ? [{
        label: 'Shared backup volume',
        required: scratch.required_bytes + target.required_bytes,
        available: Math.min(scratch.available_bytes, target.available_bytes)
      }]
    : [
        { label: 'Temporary snapshot volume', required: scratch.required_bytes, available: scratch.available_bytes },
        { label: 'Encrypted archive volume', required: target.required_bytes, available: target.available_bytes }
      ]
  return volumes.map(row => ({ ...row, shortfall: Math.max(0, row.required - row.available) }))
})

const canOverrideEstimate = computed(() => {
  const estimate = capacity.value
  return estimate && !estimate.fits && estimate.manual_override_min_free_bytes != null &&
    capacityVolumes.value.every(row => row.available > estimate.manual_override_min_free_bytes)
})

const scheduleSummary = computed(() => {
  const c = config.value
  const hh = String(c.schedule_hour ?? 3).padStart(2, '0')
  const mm = String(c.schedule_minute ?? 0).padStart(2, '0')
  const freq = c.schedule_frequency === 'weekly' ? `Weekly (${weekdays[c.schedule_weekday ?? 0]})` : 'Daily'
  const state = c.schedule_enabled ? `${freq} at ${hh}:${mm}` : `Off (${freq.toLowerCase()} at ${hh}:${mm})`
  return `${state} · ${c.schedule_timezone || 'UTC'} · Keep last ${c.retention_count ?? 7}`
})

const canSaveKey = computed(() => {
  if (keyMode.value === 'generate') return Boolean(generatedKey.value) && keyConfirmed.value
  return isValidAgeRecipient(manualRecipient.value)
})

const canVerifyRestore = computed(() => {
  const hasKey = Boolean(extractAgeSecretKey(restoreSecretKey.value))
  return hasKey && (Boolean(restoreTarget.value) || Boolean(restoreFile.value))
})

let pollTimer = null
let tickTimer = null
let reconnectTimer = null
let requestEpoch = 0

function schedulePoll () {
  clearTimeout(pollTimer)
  if (lifetime.signal.aborted || restoring.value) return
  if (busy.value) pollTimer = setTimeout(load, 1500)
}

async function load () {
  if (lifetime.signal.aborted) return
  const epoch = ++requestEpoch
  loading.value = true
  try {
    const data = await api.backups(AbortSignal.any([lifetime.signal, AbortSignal.timeout(10000)]))
    if (epoch !== requestEpoch || lifetime.signal.aborted) return
    overview.value = data
    statusError.value = ''
    if (data?.restore?.status === 'applying') {
      beginRestoreReconnect(data.restore.started_at || Date.now() / 1000, data.restore.id)
      return
    }
  } catch (err) {
    if (epoch !== requestEpoch || lifetime.signal.aborted) return
    statusError.value = err.message || 'Could not load backup status.'
  } finally {
    if (epoch === requestEpoch) loading.value = false
    schedulePoll()
  }
}

function confirmSpaceOverride () {
  if (!canOverrideEstimate.value || !canStartBackup.value || estimating.value) return
  const minimum = formatBytes(capacity.value.manual_override_min_free_bytes)
  $q.dialog({
    title: 'Try backup anyway?',
    message: `This skips the estimate once. The backup monitors disk space to leave at least ${minimum} free on each backup disk. If space runs low, it stops and removes its temporary files without deleting saved backups. Scheduled backups still use the estimate.`,
    ok: { label: 'Try backup' },
    cancel: true
  }).onOk(() => {
    if (canOverrideEstimate.value && !estimating.value) startBackup(true)
  })
}

async function startBackup (overrideSpaceEstimate = false) {
  if (!canStartBackup.value) return
  starting.value = true
  actionError.value = ''
  try {
    const started = await api.startBackupJob({
      destination: 'download',
      ...(overrideSpaceEstimate ? { override_space_estimate: true } : {})
    }, lifetime.signal)
    capacity.value = null
    if (overview.value) overview.value = { ...overview.value, job: started }
    schedulePoll()
  } catch (err) {
    if (!lifetime.signal.aborted) actionError.value = err.message || 'Could not start backup.'
  } finally {
    starting.value = false
  }
}

async function measure () {
  if (estimating.value || busy.value) return
  estimating.value = true
  estimateError.value = ''
  try {
    capacity.value = await api.backupEstimate('download', lifetime.signal)
  } catch (err) {
    if (!lifetime.signal.aborted) estimateError.value = err.message || 'Could not estimate backup size.'
  } finally {
    estimating.value = false
  }
}

async function downloadArchive (id) {
  if (downloadingId.value) return
  downloadingId.value = id
  actionError.value = ''
  try {
    const blob = await api.downloadBackup(id, lifetime.signal)
    await saveDownload(blob, `denkzeug-${id}.tar.gz.age`, 'application/octet-stream', lifetime.signal)
  } catch (err) {
    if (!lifetime.signal.aborted) actionError.value = err.message || 'Download failed.'
  } finally {
    downloadingId.value = ''
  }
}

async function copyChecksum (item) {
  try {
    await navigator.clipboard.writeText(item.sha256)
    $q.notify({ type: 'positive', message: 'SHA-256 checksum copied' })
  } catch {
    actionError.value = `SHA-256: ${item.sha256}`
  }
}

function confirmDelete (item) {
  $q.dialog({
    title: 'Delete encrypted backup?',
    message: `Snapshot ${item.id.slice(0, 8)} (${formatBytes(item.bytes)}) will be permanently removed from this server.`,
    cancel: true
  }).onOk(async () => {
    actionError.value = ''
    try {
      await api.deleteBackupArchive(item.id, lifetime.signal)
      $q.notify({ type: 'positive', message: 'Backup deleted' })
      await load()
    } catch (err) {
      actionError.value = err.message || 'Could not delete backup.'
    }
  })
}

// --- Recovery key setup dialog ---

function openKeyDialog (firstRun = false) {
  firstRunSetup.value = firstRun
  keyMode.value = 'generate'
  generatedKey.value = generateAgeKeypair()
  keyDownloaded.value = false
  keyCopied.value = false
  keyConfirmed.value = false
  manualRecipient.value = ''
  setupAutoSchedule.value = true
  keyError.value = ''
  keyDialogOpen.value = true
}

function selectKeyMode (mode) {
  keyMode.value = mode
  keyError.value = ''
  if (mode === 'generate' && !generatedKey.value) {
    generatedKey.value = generateAgeKeypair()
  }
}

function closeKeyDialog () {
  keyDialogOpen.value = false
  generatedKey.value = null
  keyConfirmed.value = false
  keyError.value = ''
}

async function downloadRecoveryKey () {
  if (!generatedKey.value) return
  try {
    const blob = new Blob([generatedKey.value.keyFileText], { type: 'text/plain;charset=utf-8' })
    const result = await saveDownload(blob, 'denkzeug-recovery-key.txt', 'text/plain', lifetime.signal)
    // The iOS sheet can be dismissed or used to share rather than save. In either
    // case leave the explicit recovery-key confirmation to the user.
    if (result.cancelled || result.shared) return
    keyDownloaded.value = true
    keyConfirmed.value = true
  } catch (err) {
    keyError.value = err.message || 'Could not save key file.'
  }
}

async function copyRecoveryKey () {
  if (!generatedKey.value) return
  try {
    await navigator.clipboard.writeText(generatedKey.value.keyFileText)
    keyCopied.value = true
    setTimeout(() => { keyCopied.value = false }, 2500)
  } catch {
    keyError.value = 'Clipboard access was blocked. Use Download key (.txt) instead.'
  }
}

async function saveKey () {
  if (!canSaveKey.value || savingKey.value) return
  savingKey.value = true
  keyError.value = ''
  const recipient = keyMode.value === 'generate' ? generatedKey.value.publicKey : manualRecipient.value.trim()
  const payload = { recipient }
  if (firstRunSetup.value) {
    payload.schedule_enabled = setupAutoSchedule.value
    payload.schedule_frequency = 'daily'
    payload.schedule_hour = 3
    payload.schedule_minute = 0
    payload.schedule_timezone = browserTimezone
    payload.retention_count = 7
  }
  try {
    const saved = await api.saveBackupConfig(payload, lifetime.signal)
    if (overview.value) overview.value = { ...overview.value, config: saved }
    const shouldStartNow = firstRunSetup.value
    closeKeyDialog()
    $q.notify({ type: 'positive', message: 'Recovery key saved' })
    await load()
    if (shouldStartNow && canStartBackup.value) await startBackup()
  } catch (err) {
    keyError.value = err.message || 'Could not save recovery key.'
  } finally {
    savingKey.value = false
  }
}

// --- Schedule dialog ---

function openScheduleDialog () {
  const c = config.value
  schedDraft.schedule_enabled = Boolean(c.schedule_enabled)
  schedDraft.schedule_frequency = c.schedule_frequency || 'daily'
  schedDraft.schedule_weekday = Number(c.schedule_weekday ?? 0)
  schedDraft.schedule_timezone = c.schedule_timezone || browserTimezone
  schedDraft.retention_count = Number(c.retention_count ?? 7)
  schedTime.value = `${String(c.schedule_hour ?? 3).padStart(2, '0')}:${String(c.schedule_minute ?? 0).padStart(2, '0')}`
  scheduleError.value = ''
  scheduleDialogOpen.value = true
}

async function toggleSchedule (enabled) {
  savingConfig.value = true
  actionError.value = ''
  try {
    const saved = await api.saveBackupConfig({ schedule_enabled: enabled }, lifetime.signal)
    if (overview.value) overview.value = { ...overview.value, config: saved }
    await load()
  } catch (err) {
    actionError.value = err.message || 'Could not update schedule.'
  } finally {
    savingConfig.value = false
  }
}

async function saveSchedule () {
  savingConfig.value = true
  scheduleError.value = ''
  const [hh, mm] = (schedTime.value || '03:00').split(':').map(n => Number.parseInt(n, 10))
  try {
    const saved = await api.saveBackupConfig({
      schedule_enabled: schedDraft.schedule_enabled,
      schedule_frequency: schedDraft.schedule_frequency,
      schedule_weekday: schedDraft.schedule_weekday,
      schedule_hour: Number.isFinite(hh) ? hh : 3,
      schedule_minute: Number.isFinite(mm) ? mm : 0,
      schedule_timezone: schedDraft.schedule_timezone || 'UTC',
      retention_count: Number(schedDraft.retention_count || 7)
    }, lifetime.signal)
    if (overview.value) overview.value = { ...overview.value, config: saved }
    scheduleDialogOpen.value = false
    $q.notify({ type: 'positive', message: 'Backup schedule updated' })
    await load()
  } catch (err) {
    scheduleError.value = err.message || 'Could not save schedule.'
  } finally {
    savingConfig.value = false
  }
}

// --- Restore dialog ---

function resetRestoreState ({ keepUpload = false } = {}) {
  if (!keepUpload && restoreUploadId.value) {
    api.discardRestoreUpload(restoreUploadId.value).catch(() => {})
  }
  restoreFile.value = null
  if (!keepUpload) restoreUploadId.value = ''
  restoreUploadSent.value = 0
  restoreUploadTotal.value = 0
  restoreStageText.value = ''
  restoreSecretKey.value = ''
  restorePreview.value = null
  restoreConfirmation.value = ''
  restorePauseSchedules.value = true
  restoreSkipSafety.value = false
  restoreError.value = ''
  restoreBusy.value = false
}

function openRestoreSavedDialog (item) {
  resetRestoreState()
  restoreTarget.value = item
  restoreDialogOpen.value = true
}

function openRestoreUploadDialog () {
  resetRestoreState()
  restoreTarget.value = null
  restoreDialogOpen.value = true
}

function closeRestoreDialog ({ keepUpload = false } = {}) {
  restoreDialogOpen.value = false
  resetRestoreState({ keepUpload })
  restoreTarget.value = null
}

function onRestoreArchivePicked (event) {
  if (restoreUploadId.value) {
    api.discardRestoreUpload(restoreUploadId.value).catch(() => {})
    restoreUploadId.value = ''
  }
  restoreFile.value = event.target?.files?.[0] ?? null
  restorePreview.value = null
  restoreError.value = ''
}

async function onRestoreKeyFilePicked (event) {
  const file = event.target?.files?.[0]
  if (!file) return
  try {
    const text = await file.text()
    const extracted = extractAgeSecretKey(text)
    if (!extracted) {
      restoreError.value = 'Selected file does not contain a valid AGE-SECRET-KEY-1… key.'
      return
    }
    restoreSecretKey.value = extracted
    restorePreview.value = null
    restoreError.value = ''
  } catch {
    restoreError.value = 'Could not read recovery key file.'
  }
}

async function uploadArchiveInChunks (file) {
  const session = await api.initRestoreUpload(lifetime.signal)
  const chunkSize = session.chunk_size || 16 * 1024 * 1024
  restoreUploadId.value = session.upload_id
  restoreUploadSent.value = 0
  restoreUploadTotal.value = file.size
  restoreStageText.value = `Uploading archive (0 / ${formatBytes(file.size)})…`

  let offset = 0
  while (offset < file.size) {
    const slice = file.slice(offset, Math.min(offset + chunkSize, file.size))
    let attempts = 0
    while (true) {
      try {
        const res = await api.appendRestoreUploadChunk(session.upload_id, offset, slice, lifetime.signal)
        offset = res.received_bytes
        restoreUploadSent.value = offset
        restoreStageText.value = `Uploading archive (${formatBytes(offset)} / ${formatBytes(file.size)})…`
        break
      } catch (err) {
        attempts++
        if (attempts >= 3 || lifetime.signal.aborted || (err.status && err.status >= 400 && err.status < 500 && err.status !== 408)) {
          throw err
        }
        await new Promise(resolve => setTimeout(resolve, 1500 * attempts))
      }
    }
  }
  restoreUploadTotal.value = 0
  return session.upload_id
}

async function pollVerification (verifyId) {
  restoreStageText.value = 'Decrypting and verifying archive checksums…'
  while (!lifetime.signal.aborted) {
    await new Promise(resolve => setTimeout(resolve, 1500))
    const data = await api.backups(AbortSignal.any([lifetime.signal, AbortSignal.timeout(10000)]))
    overview.value = data
    const st = data?.restore
    if (!st || (verifyId && st.id && st.id !== verifyId)) continue
    if (st.message) {
      const p = data?.progress
      if (p?.operation === 'verify_restore' && p.bytes_done != null && p.bytes_total > 0) {
        restoreStageText.value = `${st.message} (${formatBytes(p.bytes_done)} / ${formatBytes(p.bytes_total)})`
      } else {
        restoreStageText.value = st.message
      }
    }
    if (st.status === 'verified' && st.preview) {
      return st.preview
    }
    if (st.status === 'verify_failed' || st.status === 'failed') {
      throw new Error(st.error || st.message || 'Archive verification failed.')
    }
  }
  throw new Error('Verification cancelled.')
}

async function verifyRestore () {
  if (!canVerifyRestore.value || restoreBusy.value) return
  restoreBusy.value = true
  restoreError.value = ''
  restoreSkipSafety.value = false
  const secretKey = extractAgeSecretKey(restoreSecretKey.value)
  try {
    let payload
    if (restoreTarget.value) {
      payload = { backup_id: restoreTarget.value.id, secret_key: secretKey }
    } else {
      const uploadId = restoreUploadId.value || await uploadArchiveInChunks(restoreFile.value)
      payload = { upload_id: uploadId, secret_key: secretKey }
    }
    const started = await api.startVerifyBackupRestore(payload, lifetime.signal)
    if (started?.status === 'verified' && started.preview) {
      restorePreview.value = started.preview
    } else {
      restorePreview.value = await pollVerification(started?.id)
    }
  } catch (err) {
    restoreError.value = err.message || 'Could not verify backup archive.'
  } finally {
    restoreBusy.value = false
    restoreStageText.value = ''
    restoreUploadTotal.value = 0
  }
}

async function applyRestore () {
  if (restoreConfirmation.value !== 'RESTORE' || restoreBusy.value) return
  restoreBusy.value = true
  restoreError.value = ''
  const secretKey = extractAgeSecretKey(restoreSecretKey.value)
  try {
    const verifyToken = restorePreview.value?.verify_token || ''
    const payload = verifyToken
      ? {
          verify_token: verifyToken,
          confirmation: 'RESTORE',
          pause_schedules: restorePauseSchedules.value,
          skip_safety_snapshot: restoreSkipSafety.value
        }
      : {
          ...(restoreTarget.value ? { backup_id: restoreTarget.value.id } : { upload_id: restoreUploadId.value }),
          secret_key: secretKey,
          confirmation: 'RESTORE',
          pause_schedules: restorePauseSchedules.value,
          skip_safety_snapshot: restoreSkipSafety.value
        }
    const started = await api.applyBackupRestore(payload, lifetime.signal)
    // Keep uploaded file on server — the backup worker cleans it up once restore finishes.
    closeRestoreDialog({ keepUpload: true })
    beginRestoreReconnect(Date.now() / 1000, started?.id)
  } catch (err) {
    restoreError.value = err.message || 'Could not start restore.'
  } finally {
    restoreBusy.value = false
  }
}

function beginRestoreReconnect (startedAt, restoreId) {
  restoring.value = true
  restoreStartedAt.value = startedAt
  clearTimeout(pollTimer)
  clearTimeout(reconnectTimer)
  let sawDowntime = false
  const probe = async () => {
    if (lifetime.signal.aborted) return
    try {
      await api.health()
      if (sawDowntime || Date.now() / 1000 - startedAt > 12) {
        const data = await api.backups(AbortSignal.timeout(8000)).catch(() => null)
        const status = data?.restore
        if (status && (!restoreId || status.id === restoreId)) {
          if (status.status === 'failed' || status.status === 'completed') {
            restoring.value = false
            overview.value = data
            restoreReconnectError.value = ''
            if (status.status === 'completed') {
              $q.notify({ type: 'positive', message: 'Instance restored successfully' })
            }
            return
          }
          if (status.status === 'applying' && status.message) restoreBannerDetail.value = status.message
        }
      }
    } catch {
      sawDowntime = true
      restoreBannerDetail.value = 'Denkzeug is restarting with the restored volumes. Waiting for health check…'
    }
    // Backend is intentionally offline during writes and may stay offline for recovery.
    if (Date.now() / 1000 - startedAt >= 120) {
      restoring.value = false
      restoreReconnectError.value = 'Restore status is unavailable. It may still be running or require recovery. Ask your server administrator to check the backup broker before retrying or restarting services.'
    }
    reconnectTimer = setTimeout(probe, restoreReconnectError.value ? 15000 : 3000)
  }
  reconnectTimer = setTimeout(probe, 2500)
}

onMounted(() => {
  load()
  tickTimer = setInterval(() => { nowTick.value = Date.now() / 1000 }, 1000)
})

onBeforeUnmount(() => {
  lifetime.abort()
  clearTimeout(pollTimer)
  clearTimeout(reconnectTimer)
  clearInterval(tickTimer)
})
</script>

<style scoped>
.backup-pane { display: flex; flex-direction: column; gap: var(--space-5); }
.mono { font-family: ui-monospace, 'SFMono-Regular', Menlo, monospace; }
.text-ok { color: var(--success); }
.text-danger { color: var(--danger); }

.backup-callout { margin: 0; }
.backup-callout--ok { border-color: var(--success); background: var(--success-soft); color: var(--success); }

/* Status strip */
.backup-status-strip {
  display: flex;
  align-items: center;
  gap: var(--space-3);
  padding: var(--space-4);
  background: var(--surface-panel);
  border: 1px solid var(--border);
  border-radius: var(--radius-lg);
  box-shadow: var(--shadow-sm);
}
.backup-status-strip__icon {
  display: grid;
  place-items: center;
  flex: none;
  width: 2.4rem;
  height: 2.4rem;
  border-radius: var(--radius-md);
}
.backup-status-strip__icon--ok { background: var(--success-soft); color: var(--success); }
.backup-status-strip__icon--idle { background: var(--accent-soft); color: var(--accent); }
.backup-status-strip__icon--bad { background: var(--danger-soft); color: var(--danger); }
.backup-status-strip__copy { min-width: 0; flex: 1; }
.backup-status-strip__copy strong { display: block; font-size: .95rem; font-weight: 650; }
.backup-status-strip__copy p { margin: .15rem 0 0; }

.backup-pill {
  display: inline-flex;
  align-items: center;
  gap: .35rem;
  flex: none;
  padding: .22rem .65rem;
  border-radius: var(--radius-pill);
  font-size: .75rem;
  font-weight: 600;
}
.backup-pill .material-icons { font-size: .85rem; }
.backup-pill--ok { background: var(--success-soft); color: var(--success); }
.backup-pill--bad { background: var(--danger-soft); color: var(--danger); }
.backup-pill__dot { width: .42rem; height: .42rem; border-radius: 50%; background: currentColor; }

/* Live 4-stage progress card */
.backup-progress-card {
  display: flex;
  flex-direction: column;
  gap: var(--space-3);
  padding: var(--space-4);
  background: var(--surface-panel);
  border: 1px solid var(--border);
  border-radius: var(--radius-lg);
  box-shadow: var(--shadow-sm);
}
.backup-progress-card__head { display: flex; align-items: center; flex-wrap: wrap; gap: .35rem var(--space-2); }
.backup-progress-card__head strong { flex: 1 1 auto; min-width: 11rem; font-size: .95rem; font-weight: 650; }
.backup-progress-card__head .mono { white-space: nowrap; }
.backup-dot { width: .6rem; height: .6rem; border-radius: 50%; background: var(--accent); flex: none; }
.backup-dot--pulse { animation: backup-pulse 1.5s ease-in-out infinite; }
@keyframes backup-pulse { 0%, 100% { opacity: 1; } 50% { opacity: .35; } }
.backup-progress-track { height: 6px; border-radius: var(--radius-pill); background: var(--surface-raised); overflow: hidden; }
.backup-progress-track__bar { height: 100%; background: var(--accent); border-radius: var(--radius-pill); transition: width .35s ease; }
.backup-progress-track__bar--indeterminate { width: 42%; animation: backup-slide 1.5s ease-in-out infinite; }
@keyframes backup-slide { 0% { transform: translateX(-100%); } 100% { transform: translateX(260%); } }
.backup-progress-live {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: .25rem var(--space-3);
  font-size: .82rem;
  padding: .45rem .7rem;
  border-radius: var(--radius-md);
  background: var(--surface-raised);
}
.backup-progress-live__detail {
  min-width: 0;
  flex: 1 1 12rem;
  color: var(--text);
  font-weight: 500;
}
.backup-progress-live .mono { white-space: nowrap; flex: none; }
.backup-steps { list-style: none; margin: 0; padding: 0; display: flex; flex-direction: column; gap: .55rem; }
.backup-step { display: flex; align-items: center; gap: .6rem; font-size: .85rem; }
.backup-step__icon {
  display: grid;
  place-items: center;
  width: 1.25rem;
  height: 1.25rem;
  border-radius: 50%;
  flex: none;
}
.backup-step--done .backup-step__icon { background: var(--success); color: #fff; }
.backup-step--done .backup-step__icon .material-icons { font-size: .85rem; }
.backup-step--active .backup-step__icon { background: var(--accent-soft); }
.backup-step__dot { width: .45rem; height: .45rem; border-radius: 50%; background: var(--accent); }
.backup-step--pending .backup-step__icon { background: var(--surface-raised); border: 1px solid var(--border); }
.backup-step__label { flex: 1; }
.backup-step--active .backup-step__label { color: var(--accent); font-weight: 600; }
.backup-step--pending .backup-step__label, .backup-step--pending .backup-step__status { color: var(--text-dim); }
.backup-step--done .backup-step__status { color: var(--success); }
.backup-step--active .backup-step__status { color: var(--accent); }

/* Empty first-run state */
.backup-empty {
  display: flex;
  flex-direction: column;
  align-items: center;
  text-align: center;
  gap: var(--space-3);
  padding: var(--space-6) var(--space-4);
  background: var(--surface-panel);
  border: 1px solid var(--border);
  border-radius: var(--radius-lg);
}
.backup-empty__icon {
  display: grid;
  place-items: center;
  width: 3.25rem;
  height: 3.25rem;
  border-radius: var(--radius-lg);
  background: var(--accent-soft);
  color: var(--accent);
}
.backup-empty__icon .material-icons { font-size: 1.6rem; }
.backup-empty h2 { margin: 0; font-size: 1.05rem; font-weight: 650; }
.backup-empty p { margin: 0; max-width: 44ch; }
.backup-empty__actions { display: flex; flex-wrap: wrap; justify-content: center; gap: var(--space-2); margin-top: var(--space-1); }
.backup-reassurance {
  display: inline-flex;
  align-items: center;
  gap: .35rem;
  padding: .35rem .8rem;
  border-radius: var(--radius-pill);
  background: var(--surface-raised);
  color: var(--text);
}
.backup-reassurance .material-icons { font-size: 1rem; color: var(--success); }

/* Sections & saved backups table */
.backup-section { display: flex; flex-direction: column; gap: var(--space-3); }
.backup-section__head { display: flex; align-items: baseline; justify-content: space-between; flex-wrap: wrap; gap: var(--space-2); }
.backup-section__head h2 { margin: 0; }
.backup-section__head p { margin: .2rem 0 0; }
.backup-section__meta { display: flex; align-items: center; flex-wrap: wrap; gap: var(--space-3); }
.backup-list-empty { padding: var(--space-4) 0; border-top: 1px solid var(--border); border-bottom: 1px solid var(--border); }
.backup-list-empty p { margin: 0; }

.backup-table { display: flex; flex-direction: column; }
.backup-table__head {
  display: grid;
  grid-template-columns: minmax(11rem, 1.5fr) 6.5rem 6rem minmax(8rem, 1fr) auto;
  gap: var(--space-3);
  padding: 0 0 var(--space-2);
  border-bottom: 1px solid var(--border);
  text-transform: uppercase;
  letter-spacing: .04em;
  font-size: .7rem;
  font-weight: 650;
}
.backup-table__actions-col { width: 8.5rem; }
.backup-row {
  display: grid;
  grid-template-columns: minmax(11rem, 1.5fr) 6.5rem 6rem minmax(8rem, 1fr) auto;
  align-items: center;
  gap: var(--space-3);
  padding: var(--space-3) 0;
  border-bottom: 1px solid var(--border);
}
.backup-row__date-line { display: flex; align-items: center; gap: .45rem; flex-wrap: wrap; }
.backup-row__created strong { font-size: .88rem; font-weight: 600; }
.backup-badge {
  padding: .1rem .45rem;
  border-radius: var(--radius-pill);
  background: var(--accent-soft);
  color: var(--accent);
  font-size: .68rem;
  font-weight: 650;
}
.backup-row__size { font-size: .85rem; }
.backup-row__key { display: inline-flex; align-items: center; gap: .25rem; }
.backup-lock { font-size: .9rem; color: var(--success); }
.backup-row__actions { display: flex; align-items: center; justify-content: flex-end; gap: var(--space-2); }

/* Schedule & encryption rows */
.backup-rows { border-top: 1px solid var(--border); }
.backup-setting-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--space-3);
  padding: var(--space-3) 0;
  border-bottom: 1px solid var(--border);
}
.backup-setting-row__copy { min-width: 0; flex: 1; }
.backup-setting-row__title { display: flex; align-items: center; gap: .45rem; }
.backup-setting-row__title .material-icons { font-size: 1.05rem; color: var(--text-muted); }
.backup-setting-row__copy p { margin: .2rem 0 0 1.5rem; }
.backup-setting-row__controls { display: flex; align-items: center; gap: var(--space-2); flex: none; }

/* Quiet toggle switch */
.backup-switch { position: relative; display: inline-flex; align-items: center; cursor: pointer; }
.backup-switch input { position: absolute; opacity: 0; width: 0; height: 0; }
.backup-switch__track {
  position: relative;
  width: 2.4rem;
  height: 1.35rem;
  border-radius: var(--radius-pill);
  background: var(--border-strong);
  transition: background .18s ease;
}
.backup-switch__track::after {
  content: '';
  position: absolute;
  top: 3px;
  left: 3px;
  width: calc(1.35rem - 6px);
  height: calc(1.35rem - 6px);
  border-radius: 50%;
  background: #fff;
  transition: transform .18s ease;
}
.backup-switch input:checked + .backup-switch__track { background: var(--accent); }
.backup-switch input:checked + .backup-switch__track::after { transform: translateX(1.05rem); }
.backup-switch input:focus-visible + .backup-switch__track { outline: 2px solid var(--accent); outline-offset: 2px; }
.backup-switch input:disabled + .backup-switch__track { opacity: .45; cursor: not-allowed; }

/* Size estimate readout */
.backup-estimate-detail {
  padding: var(--space-3) var(--space-4);
  background: var(--surface-panel);
  border: 1px solid var(--border);
  border-radius: var(--radius-md);
}
.backup-estimate-detail__head,
.backup-space-list > div {
  display: flex;
  flex-wrap: wrap;
  justify-content: space-between;
  align-items: baseline;
  gap: var(--space-1) var(--space-3);
}
.backup-space-list { margin: var(--space-2) 0; font-variant-numeric: tabular-nums; }
.backup-space-list > div { padding-block: var(--space-2); border-top: 1px solid var(--border); }
.backup-space-list dd { margin: 0; }
.backup-space-list__shortfall { display: block; }
.backup-estimate-detail p { margin: 0 0 var(--space-3); }
.backup-estimate-detail__override { margin-top: var(--space-3); }
.backup-dataset-list { list-style: none; margin: var(--space-1) 0 0; padding: 0; display: grid; gap: .3rem; }
.backup-dataset-list li { display: flex; justify-content: space-between; gap: var(--space-3); }

/* Disclosures */
.backup-disclosures { display: flex; flex-direction: column; gap: var(--space-2); }
.backup-code {
  margin: var(--space-2) 0;
  padding: var(--space-3);
  background: var(--surface-code);
  border-radius: var(--radius-sm);
  font-size: .78rem;
  overflow-x: auto;
}
.backup-included-list { margin: 0; padding-inline-start: 1.1rem; display: grid; gap: .25rem; }

/* Dialogs */
.backup-dialog {
  display: flex;
  flex-direction: column;
  width: min(35rem, 94vw);
  max-height: 90vh;
  background: var(--surface-overlay);
  color: var(--text);
  border: 1px solid var(--border-strong);
  border-radius: var(--radius-lg);
  box-shadow: var(--shadow-lg);
  overflow: hidden;
}
.backup-dialog--narrow { width: min(29rem, 94vw); }
.backup-dialog__head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: var(--space-2);
  padding: var(--space-4) var(--space-5) var(--space-3);
  border-bottom: 1px solid var(--border);
}
.backup-dialog__head h2 { margin: 0; font-size: 1.05rem; font-weight: 650; }
.backup-dialog__head p { margin: .2rem 0 0; }
.backup-dialog__body {
  display: flex;
  flex-direction: column;
  gap: var(--space-3);
  padding: var(--space-4) var(--space-5);
  overflow-y: auto;
}
.backup-dialog__foot {
  display: flex;
  justify-content: flex-end;
  gap: var(--space-2);
  padding: var(--space-3) var(--space-5);
  border-top: 1px solid var(--border);
}

.backup-segmented {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 4px;
  padding: 4px;
  border-radius: var(--radius-md);
  background: var(--surface-raised);
}
.backup-segmented__btn {
  padding: .45rem .6rem;
  border: 0;
  border-radius: var(--radius-sm);
  background: transparent;
  color: var(--text-muted);
  font: inherit;
  font-size: .82rem;
  font-weight: 550;
  cursor: pointer;
}
.backup-segmented__btn.is-active {
  background: var(--surface-panel);
  color: var(--text);
  font-weight: 650;
  box-shadow: var(--shadow-sm);
}

.backup-key-header { display: flex; align-items: center; justify-content: space-between; gap: var(--space-2); }
.backup-key-box {
  padding: var(--space-3);
  background: var(--surface-app);
  border: 1px solid var(--border);
  border-radius: var(--radius-md);
  overflow-wrap: anywhere;
}
.backup-key-secret { margin: .45rem 0; font-size: .82rem; font-weight: 600; color: var(--text); user-select: all; }
.backup-key-note { margin: 0; font-family: inherit; }
.backup-key-actions { display: grid; grid-template-columns: 1fr 1fr; gap: var(--space-2); }
.backup-key-actions__primary { border-color: var(--accent); color: var(--accent); background: var(--accent-soft); }
.backup-delight-ok {
  display: flex;
  align-items: center;
  gap: .4rem;
  margin: 0;
  padding: .55rem .75rem;
  border-radius: var(--radius-sm);
  background: var(--success-soft);
  color: var(--success);
  font-weight: 600;
}
.backup-delight-ok .material-icons { font-size: 1rem; }

.backup-check { display: flex; align-items: flex-start; gap: .55rem; font-size: .85rem; cursor: pointer; }
.backup-check input { margin-top: .2rem; accent-color: var(--accent); }
.backup-schedule-inline {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--space-3);
  padding: var(--space-3);
  background: var(--surface-app);
  border: 1px solid var(--border);
  border-radius: var(--radius-md);
}
.backup-schedule-inline p { margin: .15rem 0 0; }

.backup-field { display: flex; flex-direction: column; gap: .35rem; }
.backup-field label { font-size: .82rem; font-weight: 600; }
.backup-field-grid { display: grid; grid-template-columns: 1fr 1fr; gap: var(--space-3); }
.backup-file-link { color: var(--accent); font-weight: 600; cursor: pointer; }

.backup-verify-progress {
  display: flex;
  flex-direction: column;
  gap: .45rem;
  padding: var(--space-3);
  background: var(--surface-app);
  border: 1px solid var(--border);
  border-radius: var(--radius-md);
}
.backup-verify-progress__head { display: flex; align-items: center; gap: .5rem; }
.backup-verify-progress__head > :nth-child(2) { flex: 1; }

.backup-verify-card {
  padding: var(--space-3);
  background: var(--success-soft);
  border: 1px solid var(--success);
  border-radius: var(--radius-md);
}
.backup-verify-card__head { display: flex; align-items: center; gap: .4rem; margin-bottom: .5rem; }
.backup-verify-meta { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: .4rem .8rem; margin: 0; }
.backup-verify-meta dt { color: var(--text-muted); }
.backup-verify-meta dd { margin: 0; font-weight: 600; overflow-wrap: anywhere; }

.btn--danger { background: var(--danger); color: #fff; border-color: var(--danger); }

/* Mobile stacked layout (@container or narrow screens) */
@container settings-content (max-width: 640px) {
  .backup-table__head { display: none; }
  .backup-row {
    grid-template-columns: 1fr auto;
    grid-template-areas:
      'created actions'
      'meta actions';
    gap: .35rem var(--space-2);
  }
  .backup-row__created { grid-area: created; }
  .backup-row__trigger, .backup-row__key { display: none; }
  .backup-row__size { grid-area: meta; color: var(--text-muted); font-size: .8rem; }
  .backup-row__actions { grid-area: actions; }
  .backup-row:not(.backup-row--latest) .backup-row__download { display: none; }
  .backup-status-strip { flex-wrap: wrap; }
  .backup-setting-row { flex-direction: column; align-items: stretch; }
  .backup-setting-row__copy p { margin-inline-start: 0; }
  .backup-setting-row__controls { justify-content: flex-end; }
  .backup-key-actions { grid-template-columns: 1fr; }
}
</style>
