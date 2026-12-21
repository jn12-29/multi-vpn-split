// Append this function to a Clash Verge profile script. Call it on the final config.
function withMultiVpn(config) {
  const {ui, proxy, back, gateways} = __SPLIT_SETTINGS__;
  const alias = "mvsplit";
  const remove = list => (list || []).filter(item => item.name !== alias);
  config.proxies = remove(config.proxies).concat([
    {name: alias, type: "socks5", server: "127.0.0.1", port: proxy, udp: false}
  ]);
  config.listeners = remove(config.listeners).concat([
    {name: alias, type: "socks", listen: "127.0.0.1", port: back, udp: false}
  ]);
  config["rule-providers"] = {
    ...config["rule-providers"],
    "mvsplit-auto": {
      type: "http", behavior: "classical", interval: 30, proxy: "DIRECT",
      url: "http://127.0.0.1:" + ui + "/clash/auto.yaml",
      path: "./providers/mvsplit-auto.yaml"
    }
  };
  const bypass = ["IN-PORT," + back, "PROCESS-NAME,com.docker.backend.exe",
    "PROCESS-NAME,tailscaled.exe", "PROCESS-NAME,tailscale.exe",
    "AND,((NETWORK,udp),(SRC-PORT,41641))",
    ...gateways.map(g => /^[0-9.]+$/.test(g) ? "IP-CIDR," + g + "/32,no-resolve" : "DOMAIN," + g)];
  const notBootstrap = "(NOT,((OR,((" + bypass.join("),(") + ")))))";
  const match = notBootstrap + ",(RULE-SET,mvsplit-auto,no-resolve)";
  const tcp = "(NETWORK,TCP),(OR,((IN-TYPE,TUN),(SRC-IP-CIDR,127.0.0.0/8),(SRC-IP-CIDR,::1/128)))";
  const rules = ["AND,(" + tcp + "," + match + ")," + alias, "AND,(" + match + "),REJECT"];
  config.rules = rules.concat((config.rules || []).filter(rule => !rule.includes("RULE-SET,mvsplit-auto,")));
  return config;
}
