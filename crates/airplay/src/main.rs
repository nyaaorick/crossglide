fn main() -> anyhow::Result<()> {
    crossglide_airplay::run_command("crossglide-airplay", std::env::args_os().skip(1))
}
