import { createClient } from 'https://cdn.jsdelivr.net/npm/@supabase/supabase-js/+esm'

// Same staging-host check as env-config.js/theme.js -- duplicated here (not imported) since this
// is a standalone ES module that may run before any other script on the page.
const _host = typeof window !== 'undefined' ? window.location.hostname : ''
const _isStaging = _host.startsWith('dev.') || _host.includes('staging')
const SUPABASE_URL = _isStaging ? 'https://hyejyrvxkbvjecfapryj.supabase.co' : 'https://hvhnfttrfouajlyhvunq.supabase.co'
const SUPABASE_KEY = _isStaging
  ? 'sb_publishable_BK_wP2t-qWV_lqysWG8lMw_5CAkRmbt' // pragma: allowlist secret -- publishable key, public by design
  : 'sb_publishable_MhYQksUcHaJur_Yzf5Dj2w_GNPUisxB' // pragma: allowlist secret -- publishable key, public by design

export const supabase = createClient(SUPABASE_URL, SUPABASE_KEY)