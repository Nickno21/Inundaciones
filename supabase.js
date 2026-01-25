// Supabase client setup
const { createClient } = require("@supabase/supabase-js");

const SUPABASE_URL = "https://ugwaakrkahuvinixssmr.supabase.co";
const SUPABASE_ANON_KEY =
  "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJpc3MiOiJzdXBhYmFzZSIsInJlZiI6InVnd2Fha3JrYWh1dmluaXhzc21yIiwicm9sZSI6ImFub24iLCJpYXQiOjE3NjYzNDgyNzYsImV4cCI6MjA4MTkyNDI3Nn0.lA6Cpc6t25EtJl4xIC5jUvsWknQgZviCK_ipfdx4wIE";

const supabase = createClient(SUPABASE_URL, SUPABASE_ANON_KEY);

module.exports = supabase;
