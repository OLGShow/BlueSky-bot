# Configuration Structure

The configuration system uses a clear separation of concerns:

## `/opt/bluesky-bot/bot_config.json` (Live Configuration)
- **Live configuration file** that the bot can update dynamically
- Contains operational parameters like `post_strategies`, `viral_content_settings`, and other runtime settings
- The bot reads this file at startup and can modify it during operation
- Represents the live, mutable state of the bot's behavior
- Should NOT be used for system configuration - only for runtime parameters

## `/etc/bluesky-bot/.env` (Environment Variables)
- **Single source of truth for environment variables**
- Used by systemd's `EnvironmentFile` directive in the systemd unit file
- Contains sensitive configuration like API keys, credentials, and system-level settings
- Should be edited only through system management (e.g., `sudo nano /etc/bluesky-bot/.env`)
- Primary mechanism for system configuration

## `/opt/bluesky-bot/.env` (Secondary dotenv)
- **Secondary dotenv (no override)** that applies only variables not already set by systemd
- Loaded with `dotenv` with `override=False`, meaning it cannot override critical system variables
- Used for environment-specific overrides without modifying the main system configuration
- Helpful for development or testing environments where local overrides are needed

## `/etc/bluesky-bot/bot_config.json` (Deprecated/Removed)
- **No longer used** in the system
- Previously existed as a copy of the bot's configuration but served no operational purpose
- Was officially deprecated and will be completely removed from the repository
- Its removal prevents confusion between system configuration and runtime parameters

## Key Principles
1. **Separation of concerns**: System configuration (`.env`) vs. runtime parameters (`bot_config.json`)
2. **Single source of truth**: `/etc/bluesky-bot/.env` is the primary configuration source for systemd
3. **Runtime flexibility**: `/opt/bluesky-bot/bot_config.json` allows the bot to adjust behavior without restarting
4. **Security**: Sensitive credentials remain in `/etc/bluesky-bot/.env` with proper file permissions
