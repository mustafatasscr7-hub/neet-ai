import { createClient } from 'https://cdn.jsdelivr.net/npm/@supabase/supabase-js/+esm'

const SUPABASE_URL = 'https://hvhnfttrfouajlyhvunq.supabase.co'
const SUPABASE_KEY = 'sb_publishable_MhYQksUcHaJur_Yzf5Dj2w_GNPUisxB' // pragma: allowlist secret -- publishable key, public by design

export const supabase = createClient(SUPABASE_URL, SUPABASE_KEY)