import ipaddress
import pathlib
import re
import tempfile
import unittest

from scripts import audit_rules, validate_rules


ROOT = pathlib.Path(__file__).resolve().parents[1]
INI = ROOT / "Config/ACL4SSR_Online_Full.ini"


def render_members(definition, node_names):
    """Subconverter's documented plain regex and []literal group syntax."""
    members = []
    for selector in validate_rules.group_selectors(definition):
        if selector.startswith("[]"):
            members.append(selector[2:])
        else:
            members.extend(name for name in node_names if re.search(selector, name) and name not in members)
    return members or ["DIRECT"]  # Subconverter's empty-group behavior.


class RoutingSemanticsTests(unittest.TestCase):
    def setUp(self):
        self.text = INI.read_text(encoding="utf-8")
        self.definitions = validate_rules.parse_custom_group_definitions(self.text.splitlines())

    def check_mutation(self, text):
        with tempfile.TemporaryDirectory() as directory:
            path = pathlib.Path(directory) / "config.ini"
            path.write_text(text, encoding="utf-8")
            return validate_rules.validate_ini(path)

    def test_bilibili_keeps_explicit_media_policy_before_gfwlist(self):
        # An upstream GFWList addition must not silently change the existing
        # service policy. Its exact overlap is reviewed in audit-baseline.json.
        ordered = audit_rules.collect_ranked_rules(self.text.splitlines())
        for host in ("bilibili.tv", "www.bilibili.tv", "bilibili.com", "www.bilibili.com"):
            with self.subTest(host=host):
                winner = next(rule for rule in ordered if (
                    rule["type"] == "DOMAIN" and host == rule["value"] or
                    rule["type"] == "DOMAIN-SUFFIX" and
                    (host == rule["value"] or host.endswith("." + rule["value"])) or
                    rule["type"] == "DOMAIN-KEYWORD" and rule["value"] in host
                ))
                self.assertEqual(winner["target"], "🌏 国内媒体")
                self.assertEqual(audit_rules.source_name(winner), "Rules/Ruleset/Active/ChinaMedia.list")
        self.assertEqual(
            validate_rules.group_selectors(self.definitions["🌏 国内媒体"])[0], "[]DIRECT"
        )

    def test_yandex_metrica_keeps_privacy_policy_before_gfwlist(self):
        # Preserve the existing privacy route when GFWList also lists Metrica.
        for config in sorted((ROOT / "Config").glob("*.ini")):
            lines = config.read_text(encoding="utf-8").splitlines()
            ordered = audit_rules.collect_ranked_rules(lines)

            def first_domain_match(host):
                return next((
                    rule for rule in ordered if (
                        rule["type"] == "DOMAIN" and host == rule["value"] or
                        rule["type"] == "DOMAIN-SUFFIX" and
                        (host == rule["value"] or host.endswith("." + rule["value"])) or
                        rule["type"] == "DOMAIN-KEYWORD" and rule["value"] in host
                    )
                ), None)

            for host in ("mc.yandex.ru", "api.mc.yandex.ru"):
                with self.subTest(config=config.name, host=host):
                    winner = first_domain_match(host)
                    self.assertIsNotNone(winner)
                    self.assertEqual(winner["target"], "🔒 隐私保护")
                    self.assertEqual(winner["raw"], "DOMAIN-SUFFIX,mc.yandex.ru")
                    self.assertEqual(audit_rules.source_name(winner), "Rules/Outputs/MergedPrivacy.list")

            with self.subTest(config=config.name):
                sibling = first_domain_match("disk.yandex.ru")
                self.assertIsNotNone(sibling)
                self.assertEqual(sibling["target"], "🚀 节点选择")
                for host in ("yandex.ru", "notmc.yandex.ru", "mc.yandex.ru.example"):
                    self.assertIsNone(first_domain_match(host), host)
                groups = validate_rules.parse_custom_group_definitions(lines)
                self.assertEqual(validate_rules.group_selectors(groups["🔒 隐私保护"])[0], "[]REJECT-DROP")

    def test_original_claude_indirect_direct_route_is_rejected(self):
        text = self.text.replace("🎭 Claude`select`[]🎭 Claude 自动", "🎭 Claude`select`[]🚀 节点选择")
        self.assertTrue(any("reaches DIRECT" in error for error in self.check_mutation(text)))

    def test_proxy_only_regex_group_cannot_fall_back_to_direct(self):
        definitions = {"🎭 Claude": "🎭 Claude`select`.*"}
        self.assertTrue(any("no nodes match" in error for error in validate_rules.validate_proxy_only_groups(definitions)))

    def test_claude_remains_proxy_only_with_mixed_unknown_or_no_nodes(self):
        for nodes in (["香港 Test", "日本 Test"], ["Unlabelled Test"], []):
            with self.subTest(nodes=nodes):
                groups = {name: render_members(value, nodes) for name, value in self.definitions.items()}
                pending, visited = ["🎭 Claude"], set()
                while pending:
                    name = pending.pop()
                    self.assertNotEqual(name, "DIRECT")
                    if name in visited:
                        continue
                    visited.add(name)
                    pending.extend(groups.get(name, []))

    def test_regions_contain_only_matching_nodes_or_reject(self):
        samples = {
            "🇩🇪 德国节点": "德国 Test", "🇭🇰 香港节点": "香港 Test",
            "🇯🇵 日本节点": "日本 Test", "🇺🇸 美国节点": "美国 Test",
            "🇨🇳 台湾节点": "台湾 Test", "🇸🇬 狮城节点": "新加坡 Test", "🇰🇷 韩国节点": "韩国 Test",
        }
        for group, node in samples.items():
            with self.subTest(group=group):
                self.assertEqual(render_members(self.definitions[group], list(samples.values())), [node, "REJECT"])
                self.assertEqual(render_members(self.definitions[group], ["Unlabelled Test"]), ["REJECT"])

    def test_global_member_in_region_is_rejected(self):
        old = self.definitions["🇭🇰 香港节点"]
        text = self.text.replace(old, old.replace("[]REJECT", "[]♻️ 自动选择"))
        self.assertTrue(any("region isolation" in error for error in self.check_mutation(text)))

    def test_netflix_regex_and_default_group_are_separate(self):
        members = render_members(self.definitions["🎥 奈飞视频"], ["NF Test", "Netflix Test", "普通节点"])
        self.assertIn("NF Test", members)
        self.assertIn("Netflix Test", members)
        self.assertIn("🚀 节点选择", members)
        self.assertNotIn("普通节点", members)

    def test_original_fused_netflix_regex_is_rejected(self):
        text = self.text.replace("|Media)`[]🚀 节点选择", "|Media)[]🚀 节点选择")
        self.assertTrue(any("invalid regex" in error for error in self.check_mutation(text)))

    def test_onedrive_first_domain_match_uses_dedicated_group(self):
        ordered = []
        for line in self.text.splitlines():
            if not line.startswith("surge_ruleset="):
                continue
            group, source = line.split("=", 1)[1].split(",", 1)
            path = validate_rules.local_path_from_raw_url(source)
            if path is None:
                continue
            for rule in path.read_text(encoding="utf-8").splitlines():
                if rule.startswith(("DOMAIN,", "DOMAIN-SUFFIX,", "DOMAIN-KEYWORD,")):
                    kind, value = rule.split(",")[:2]
                    ordered.append((kind, value, group))
        for host in ("onedrive.live.com", "photos.live.com", "storage.live.com", "skydrive.wns.windows.com", "api.1drv.com", "sharepoint.com"):
            with self.subTest(host=host):
                for kind, value, group in ordered:
                    matched = (kind == "DOMAIN" and host == value or
                               kind == "DOMAIN-SUFFIX" and (host == value or host.endswith("." + value)) or
                               kind == "DOMAIN-KEYWORD" and value in host)
                    if matched:
                        self.assertEqual(group, "Ⓜ️ 微软云盘")
                        break
                else:
                    self.fail(f"no rule matched {host}")

    def test_original_onedrive_precedence_is_rejected(self):
        lines = self.text.splitlines()
        a = next(i for i, line in enumerate(lines) if "/OneDrive.list" in line)
        b = next(i for i, line in enumerate(lines) if "/MicrosoftDirect.list" in line)
        lines[a], lines[b] = lines[b], lines[a]
        self.assertTrue(any("OneDrive.list must precede" in error for error in self.check_mutation("\n".join(lines))))

    def test_apple_update_cnames_precede_shared_cdn_classification(self):
        ordered = []
        for line in self.text.splitlines():
            if not line.startswith("surge_ruleset="):
                continue
            group, source = line.split("=", 1)[1].split(",", 1)
            path = validate_rules.local_path_from_raw_url(source)
            if source.startswith("[]"):
                rules = [source[2:]]
            else:
                rules = path.read_text(encoding="utf-8").splitlines() if path else []
            for rule in rules:
                if rule.startswith(("DOMAIN,", "DOMAIN-SUFFIX,", "DOMAIN-KEYWORD,")):
                    kind, value = rule.split(",")[:2]
                    ordered.append((kind, value, group, path.name if path else "inline"))

        def first_match(host):
            return next((group, source) for kind, value, group, source in ordered
                        if (kind == "DOMAIN" and host == value or
                            kind == "DOMAIN-SUFFIX" and (host == value or host.endswith("." + value)) or
                            kind == "DOMAIN-KEYWORD" and value in host))

        for host in ("mesu.apple.com", "mesu-china.apple.com.akadns.net",
                     "mesu-cdn.apple.com.akadns.net", "mesu-cdn.origin-apple.com.akadns.net",
                     "gs.apple.com", "gdmf.apple.com", "wkms-public.apple.com",
                     "fcs-keys-pub-prod.cdn-apple.com", "updates.cdn-apple.com"):
            with self.subTest(host=host):
                self.assertEqual(first_match(host), ("🍎 苹果服务", "AppleDirect.list"))

        self.assertEqual(first_match("unrelated.akadns.net"), ("🎯 全球直连", "MicrosoftDirect.list"))
        self.assertEqual(first_match("safebrowsing.apple"), ("🚀 节点选择", "AppleProxy.list"))
        self.assertEqual(first_match("onedrive.live.com"), ("Ⓜ️ 微软云盘", "OneDrive.list"))
        self.assertIn(first_match("ca.iadsdk.apple.com")[0], ("🛑 广告拦截", "🔒 隐私保护"))

    def test_explicit_service_routes_preserve_existing_tracking_blocks(self):
        ordered = []
        for line in self.text.splitlines():
            if not line.startswith("surge_ruleset="):
                continue
            group, source = line.split("=", 1)[1].split(",", 1)
            if source.startswith("[]"):
                rules = [source[2:]]
            else:
                path = validate_rules.local_path_from_raw_url(source)
                rules = path.read_text(encoding="utf-8").splitlines() if path else []
            for rule in rules:
                if rule.startswith(("DOMAIN,", "DOMAIN-SUFFIX,", "DOMAIN-KEYWORD,")):
                    kind, value = rule.split(",")[:2]
                    ordered.append((kind, value, group))

        def first_policy(host):
            return next((
                group for kind, value, group in ordered
                if (kind == "DOMAIN" and host == value or
                    kind == "DOMAIN-SUFFIX" and (host == value or host.endswith("." + value)) or
                    kind == "DOMAIN-KEYWORD" and value in host)
            ), None)

        expected = {
            "www.ebay.com.hk": "🎯 全球直连",
            "ocswf.ebay.com.hk": "🎯 全球直连",
            "devicebind.ebay.com.hk": "🎯 全球直连",
            "www.ebay.com": "🎯 全球直连",
            "ir.ebaystatic.com": "🎯 全球直连",
            "cas.avalon.perfdrive.com": "🎯 全球直连",
            "global-help.ozon.com": "🎯 全球直连",
            "zh.zlib.li": "🚀 节点选择",
            "invalid": "REJECT",
            "this-url-does-not-exist-probe.invalid": "REJECT",
        }
        for host, policy in expected.items():
            with self.subTest(host=host):
                self.assertEqual(first_policy(host), policy)

        for host in ("epnt.ebay.com", "monitor.ebay.com", "pulsar.ebay.com"):
            with self.subTest(tracking_host=host):
                self.assertIn(first_policy(host), ("🛑 广告拦截", "🔒 隐私保护"))

    def test_ruleset_targets_accept_builtins_but_reject_unknown_names(self):
        self.assertEqual(self.check_mutation(self.text), [])
        text = self.text.replace("surge_ruleset=REJECT,[]DOMAIN-SUFFIX,invalid",
                                 "surge_ruleset=REJET,[]DOMAIN-SUFFIX,invalid")
        self.assertTrue(any("ruleset target 'REJET'" in error for error in self.check_mutation(text)))

    def test_resolver_and_apple_ip_proxy_routes_are_exact_and_wired_to_proxy(self):
        addresses = (
            "1.1.1.1", "1.0.0.1",
            "2620:149:af1::10", "2620:149:af6::10", "2a01:b740:a30:2000::171",
            "2403:300:a16:1000::31", "2403:300:a30:1000::11", "2403:300:a30:1000::41",
            "2403:300:a0e:2000::141", "2403:300:a0e:1000::301",
            "2403:300:a0e:1000::81", "2403:300:a0e:2000::181", "2403:300:a0e:1000::11",
        )
        for config_path in sorted((ROOT / "Config").glob("*.ini")):
            networks = []
            for line in config_path.read_text(encoding="utf-8").splitlines():
                if not line.startswith("surge_ruleset="):
                    continue
                group, source = line.split("=", 1)[1].split(",", 1)
                path = validate_rules.local_path_from_raw_url(source)
                rules = [source[2:]] if source.startswith("[]") else path.read_text(encoding="utf-8").splitlines()
                for rule in rules:
                    if rule.startswith(("IP-CIDR,", "IP-CIDR6,")):
                        parts = rule.split(",")
                        networks.append((ipaddress.ip_network(parts[1]), group, parts[2:]))

            for address in addresses:
                ip = ipaddress.ip_address(address)
                with self.subTest(config=config_path.name, address=address):
                    matched = next((entry for entry in networks if ip in entry[0]), None)
                    self.assertEqual(matched, (ipaddress.ip_network(f"{address}/{ip.max_prefixlen}"), "🚀 节点选择", ["no-resolve"]))
                    for neighbor in (ip - 1, ip + 1):
                        self.assertFalse(any(neighbor in network for network, _, _ in networks))
            self.assertFalse(any(ipaddress.ip_address("2620:149:af0::10") in network for network, _, _ in networks))

    def test_wechat_observed_address_is_exact_and_wired_to_direct(self):
        ip = ipaddress.ip_address("43.171.114.78")
        for config_path in sorted((ROOT / "Config").glob("*.ini")):
            networks = []
            for line in config_path.read_text(encoding="utf-8").splitlines():
                if not line.startswith("surge_ruleset="):
                    continue
                group, source = line.split("=", 1)[1].split(",", 1)
                path = validate_rules.local_path_from_raw_url(source)
                rules = [source[2:]] if source.startswith("[]") else path.read_text(encoding="utf-8").splitlines()
                for rule in rules:
                    if rule.startswith("IP-CIDR,"):
                        parts = rule.split(",")
                        networks.append((ipaddress.ip_network(parts[1]), group, parts[2:]))
            with self.subTest(config=config_path.name):
                matched = next((entry for entry in networks if ip in entry[0]), None)
                self.assertEqual(matched, (ipaddress.ip_network("43.171.114.78/32"), "🎯 全球直连", ["no-resolve"]))
                for neighbor in (ip - 1, ip + 1):
                    self.assertFalse(any(neighbor in network for network, _, _ in networks))

    def test_google_api_ip_fallback_preserves_named_service_policies(self):
        addresses = ("172.217.114.4", "172.217.115.4", "172.217.116.4", "172.217.118.4")
        path = ROOT / "Rules/Ruleset/Active/GoogleAPIProxy.list"
        self.assertEqual(
            [line for line in path.read_text().splitlines() if line and not line.startswith("#")],
            [f"IP-CIDR,{address}/32,no-resolve" for address in addresses])
        for config_path in sorted((ROOT / "Config").glob("*.ini")):
            ordered = []
            for line in config_path.read_text().splitlines():
                if not line.startswith("surge_ruleset="):
                    continue
                group, source = line.split("=", 1)[1].split(",", 1)
                rules = [source[2:]] if source.startswith("[]") else validate_rules.local_path_from_raw_url(source).read_text().splitlines()
                for rule in rules:
                    if rule and not rule.startswith("#"):
                        parts = rule.split(",")
                        ordered.append((parts[0], parts[1] if len(parts) > 1 else "", group))

            def first_policy(address, host=""):
                ip = ipaddress.ip_address(address)
                for kind, value, group in ordered:
                    if (kind == "DOMAIN" and host == value or
                        kind == "DOMAIN-SUFFIX" and (host == value or host.endswith("." + value)) or
                        kind == "DOMAIN-KEYWORD" and value in host):
                        return group
                    if kind in ("IP-CIDR", "IP-CIDR6") and ip in ipaddress.ip_network(value):
                        return group
                    if kind == "FINAL":
                        return group
                return None

            for address in addresses:
                with self.subTest(config=config_path.name, address=address):
                    self.assertEqual(first_policy(address), "🚀 节点选择")
                    self.assertEqual(first_policy(address, "firebaselogging.googleapis.com"), "🔒 隐私保护")
                    self.assertEqual(first_policy(address, "api.deps.dev"), "🎯 全球直连")
                    self.assertEqual(first_policy(address, "us.i.posthog.com"), "REJECT")
                    for neighbor in (ipaddress.ip_address(address) - 1, ipaddress.ip_address(address) + 1):
                        self.assertEqual(first_policy(str(neighbor)), "🐟 漏网之鱼")
            last_domain = max(i for i, (kind, _, _) in enumerate(ordered) if kind.startswith("DOMAIN"))
            first_google_ip = next(i for i, (_, value, _) in enumerate(ordered) if value == addresses[0] + "/32")
            self.assertLess(last_domain, first_google_ip)

    def test_web_service_routes_preserve_privacy_blocks_and_dedicated_ai_policies(self):
        # 只按精确主机放行的条目：父域另有策略，合成 child.<host> 会命中父域规则而不是这条。
        exact_only_hosts = {
            "apple-relay.apple.com",
            "apple-relay.cloudflare.com",
            "cp4.cloudflare.com",
        }
        expected = {
            "api.adoptium.net": "🎯 全球直连",
            "services.gradle.org": "🎯 全球直连",
            "plugins.gradle.org": "🎯 全球直连",
            "plugins-artifacts.gradle.org": "🎯 全球直连",
            "ghfast.top": "🚀 节点选择",
            "esim.gg": "🎯 全球直连",
            "account.esim.gg": "🎯 全球直连",
            "api.esim.gg": "🎯 全球直连",
            "forum.naixi.net": "🎯 全球直连",
            "www.wenziwanka.com": "🎯 全球直连",
            r"www\\.wenziwanka.com": "🎯 全球直连",
            "static.toss.im": "🎯 全球直连",
            "cdn.cookielaw.org": "🎯 全球直连",
            "cookies-data.onetrust.io": "🎯 全球直连",
            "geolocation.onetrust.com": "🎯 全球直连",
            "careers.amd.com": "🎯 全球直连",
            "app.jibecdn.com": "🎯 全球直连",
            "assets.jibecdn.com": "🎯 全球直连",
            "cms.jibecdn.com": "🎯 全球直连",
            "cdn02.icims.com": "🎯 全球直连",
            "f2pool.zendesk.com": "🎯 全球直连",
            "api.oaistatsig.com": "REJECT",
            "featureassets.org": "🎯 全球直连",
            "prodregistryv2.org": "🔒 隐私保护",
            "eosh.epicgamescdn.com": "🎮 游戏直连",
            "tattle.api.osano.com": "REJECT",
            "stc.nektony.com": "REJECT",
            "apk2.nektony.com": "🚀 节点选择",
            "download.nektony.com": "🎯 全球直连",
            "update.videolan.org": "🎯 全球直连",
            "update.keka.io": "🎯 全球直连",
            "mos.caldis.me": "🎯 全球直连",
            "stunserver.stunprotocol.org": "REJECT",
            "stun.syncthing.net": "REJECT",
            "global.stun.twilio.com": "🚀 节点选择",
            "jp1.stun.twilio.com": "🚀 节点选择",
            "sg1.stun.twilio.com": "🚀 节点选择",
            "us1.stun.twilio.com": "🚀 节点选择",
            "stun.nextcloud.com": "🚀 节点选择",
            "gavatar.staticimgs.com": "🚀 节点选择",
            "icon.gateimg.com": "🚀 节点选择",
            "static.panpno.com": "🚀 节点选择",
            "prediction-ws.gateio.ws": "🚀 节点选择",
            "cache.consentframework.com": "🚀 节点选择",
            "api.consentframework.com": "🚀 节点选择",
            "cmp.osano.com": "🚀 节点选择",
            "2img.net": "🚀 节点选择",
            "illipro.net": "🚀 节点选择",
            "i.servimg.com": "🚀 节点选择",
            "illiweb.com": "🚀 节点选择",
            "eu-aa.online-metrix.net": "REJECT",
            "snssdk.zudanje.com": "REJECT",
            "gimg2.gateimg.com": "🚀 节点选择",
            "icon.staticimgs.com": "🚀 节点选择",
            "gimg2.staticimgs.com": "🚀 节点选择",
            "gimg.staticimgs.com": "🚀 节点选择",
            "spot-webws.wsbridge.com": "🚀 节点选择",
            "fx-webws.wsbridge.com": "🚀 节点选择",
            "safetrade.com": "🚀 节点选择",
            "bsbsb.top": "🎯 全球直连",
            "www.bsbsb.top": "🎯 全球直连",
            "acroipm2.adobe.com": "REJECT",
            "adobeid-na1.services.adobe.com": "🚀 节点选择",
            "geo-dc.adobe.com": "🚀 节点选择",
            "dc-api.adobe.io": "🚀 节点选择",
            "commerce.adobe.com": "🚀 节点选择",
            "h64.online-metrix.net": "REJECT",
            "aa.online-metrix.net": "REJECT",
            "contendvc.cnouyi.pizza": "REJECT",
            "www.okx.com.cdn.cloudflare.net": "🚀 节点选择",
            "www\\.okx.com.cdn.cloudflare.net": "🚀 节点选择",
            "web3.okx.com.cdn.cloudflare.net": "🚀 节点选择",
            "wspri.okx.com.cdn.cloudflare.net": "🚀 节点选择",
            "wsdexpri.okx.com.cdn.cloudflare.net": "🚀 节点选择",
            "analytics.brew.sh": "REJECT",
            r"analytics.brew\.sh": "REJECT",
            "fast.fonts.net": "REJECT",
            "computerhistory.org": "🎯 全球直连",
            "www.computerhistory.org": "🚀 节点选择",
            r"www\.computerhistory.org": "🚀 节点选择",
            "images.fallout.wiki": "🎮 游戏代理",
            "commandcode.ai": "🚀 节点选择",
            "api.commandcode.ai": "🚀 节点选择",
            "r.jina.ai": "🚀 节点选择",
            "api.pullpush.io": "🚀 节点选择",
            "linustechtips.com": "🚀 节点选择",
            "forums.developer.nvidia.com": "🚀 节点选择",
            "ota.nvidia.com": "🚀 节点选择",
            "www.keebtalk.com": "🚀 节点选择",
            r"www\.keebtalk.com": "🚀 节点选择",
            "cdn.shopify.com": "🚀 节点选择",
            "easylist.to": "🚀 节点选择",
            "download.blender.org": "🚀 节点选择",
            "cua.ai": "🚀 节点选择",
            "models.dev": "🚀 节点选择",
            "eu.i.posthog.com": "REJECT",
            "us.i.posthog.com": "REJECT",
            "aistacknav.com": "🚀 节点选择",
            "analytics.aistacknav.com": "REJECT",
            "wiki.eufymake.com": "🚀 节点选择",
            "openrgb.org": "🎯 全球直连",
            "softwareupdate.pilotmoon.com": "🚀 节点选择",
            "pilotmoon.com": "🚀 节点选择",
            "chub.ai": "🚀 节点选择",
            "gateway.chub.ai": "🚀 节点选择",
            "ro.chub.ai": "🎯 全球直连",
            "avatars.charhub.io": "🎯 全球直连",
            "odo.chub.ai": "REJECT",
            "code.trygravity.ai": "REJECT",
            "api.trygravity.ai": "REJECT",
            "cdn.humanbehavior.co": "REJECT",
            "ingest.humanbehavior.co": "REJECT",
            "artalk.bambulab.com": "🚀 节点选择",
            "e.bambulab.com": "🎯 全球直连",
            "wiki.bambulab.com": "🎯 全球直连",
            "bambulab.com": "🎯 全球直连",
            "forum.bambulab.com": "🚀 节点选择",
            "www.sunlu.com": "🎯 全球直连",
            r"www\.sunlu.com": "🎯 全球直连",
            "images.squarespace-cdn.com": "🚀 节点选择",
            "btrfs.readthedocs.io": "🎯 全球直连",
            "code.jquery.com": "🚀 节点选择",
            "evoxt.com": "🎯 全球直连",
            "console.evoxt.com": "🎯 全球直连",
            "chat.novixlink.com": "🎯 全球直连",
            "novixlink.com": "🚀 节点选择",
            "download.documentfoundation.org": "🎯 全球直连",
            "mirrors.iu13.net": "🎯 全球直连",
            "updatest.app": "🎯 全球直连",
            "static.cloudflareinsights.com": "REJECT",
            "portal.nousresearch.com": "🚀 节点选择",
            "web-assets.nousresearch.com": "🚀 节点选择",
            "inference-api.nousresearch.com": "🚀 节点选择",
            "hermes-agent.nousresearch.com": "🚀 节点选择",
            "hermes-assets.nousresearch.com": "🚀 节点选择",
            "openrouter.ai": "🚀 节点选择",
            "search.parallel.ai": "🎯 全球直连",
            "api.deps.dev": "🎯 全球直连",
            "rdap.arin.net": "🚀 节点选择",
            "ffmpeg.martin-riedl.de": "🚀 节点选择",
            "static.rust-lang.org": "🚀 节点选择",
            "open-design.ai": "🚀 节点选择",
            "amr-api.open-design.ai": "🚀 节点选择",
            "r.open-design.ai": "🚀 节点选择",
            "a300.stripecdn.com": "🚀 节点选择",
            "b.stripecdn.com": "🚀 节点选择",
            "nodejs.org": "🚀 节点选择",
            "cdn.playwright.dev": "🚀 节点选择",
            "api.ipapi.is": "🚀 节点选择",
            "ipwho.is": "🚀 节点选择",
            "get.geojs.io": "🚀 节点选择",
            "harmless-tapir-303.convex.cloud": "🚀 节点选择",
            "s3proxy-alp2-covers.cdn-zlib.sk": "🚀 节点选择",
            "gateway.fe2.apple-dns.net": "🍎 苹果服务",
            "apple-relay.apple.com": "🤖 OpenAI",
            "apple-relay.cloudflare.com": "🤖 OpenAI",
            "apple-relay.fastly-edge.com": "🤖 OpenAI",
            "apple-relay.mask.apple-dns.net": "🤖 OpenAI",
            "cp4.cloudflare.com": "🤖 OpenAI",
            "ohttp-relay1.fastly-edge.com": "🍎 苹果服务",
            "ocsp.usertrust.com": "🎯 全球直连",
            "ocsp.comodoca.com": "🎯 全球直连",
            "cdn.simpleicons.org": "🎯 全球直连",
            "freebuff.com": "🚀 节点选择",
            "codebuff.com": "🚀 节点选择",
            "www.codebuff.com": "🚀 节点选择",
            "sstats.adobe.com": "REJECT",
            "auth.services.adobe.com": "🎯 全球直连",
            "acrobat.adobe.com": "🎯 全球直连",
            "api.paradox-interactive.com": "🎮 游戏直连",
            "revocation-prod.paradox-interactive.com": "🎮 游戏直连",
            "metadata-assets.paradox-interactive.com": "🎮 游戏代理",
            "distribution-fastly-prod.paradox-interactive.com": "🎮 游戏代理",
            "mods.paradoxplaza.com": "🎮 游戏代理",
            "www.paradoxinteractive.com": "🎮 游戏代理",
            r"www\.paradoxinteractive.com": "🎮 游戏代理",
            "launcher.paradoxinteractive.com": "🎮 游戏代理",
            "prod-telemetry.paradox-interactive.com": "REJECT",
            "rog-live-service.asus.com": "🚀 节点选择",
            "repository.certum.pl": "🎯 全球直连",
            "subca.repository.certum.pl": "🎯 全球直连",
            "crt.sectigo.com": "🎯 全球直连",
            "x1.c.lencr.org": "🎯 全球直连",
            "yr.c.lencr.org": "🎯 全球直连",
            "e8.c.lencr.org": "🎯 全球直连",
            "www.certum.eu": "🚀 节点选择",
            r"www\.certum.eu": "🚀 节点选择",
            "s3.us-west-1.wasabisys.com": "🚀 节点选择",
            "opencode.ai": "🚀 节点选择",
            "docs.macrocosmos.ai": "🎯 全球直连",
            "iota.macrocosmos.ai": "🎯 全球直连",
            "tah.iota.macrocosmos.ai": "🚀 节点选择",
            "ams3.digitaloceanspaces.com": "🚀 节点选择",
            "assets.crunchdao.com": "🚀 节点选择",
            "astral.sh": "🎯 全球直连",
            "releases.astral.sh": "🎯 全球直连",
            "www.desearch.ai": "🎯 全球直连",
            r"www\.desearch.ai": "🎯 全球直连",
            "www.gigabyte.com": "🚀 节点选择",
            r"www\.gigabyte.com": "🚀 节点选择",
            "static.gigabyte.com": "🎯 全球直连",
            "deprecated.png": "REJECT",
        }
        for config_path in sorted((ROOT / "Config").glob("*.ini")):
            ordered = []
            for line in config_path.read_text(encoding="utf-8").splitlines():
                if not line.startswith("surge_ruleset="):
                    continue
                group, source = line.split("=", 1)[1].split(",", 1)
                if source.startswith("[]"):
                    rules = [source[2:]]
                else:
                    path = validate_rules.local_path_from_raw_url(source)
                    self.assertIsNotNone(path, f"unsupported ruleset source in {config_path.name}")
                    rules = path.read_text(encoding="utf-8").splitlines()
                for rule in rules:
                    if rule.startswith(("DOMAIN,", "DOMAIN-SUFFIX,", "DOMAIN-KEYWORD,")):
                        kind, value = rule.split(",")[:2]
                        ordered.append((kind, value, group))

            def first_policy(host):
                return next((
                    group for kind, value, group in ordered
                    if (kind == "DOMAIN" and host == value or
                        kind == "DOMAIN-SUFFIX" and (host == value or host.endswith("." + value)) or
                        kind == "DOMAIN-KEYWORD" and value in host)
                ), None)

            for host, policy in expected.items():
                with self.subTest(config=config_path.name, service=host):
                    self.assertEqual(first_policy(host), policy)

            # 精确主机只改自己；同名子域继续跟随父域策略（Apple 组 / Cloudflare 组）。
            for host, policy in {
                "child.apple-relay.apple.com": "🍎 苹果服务",
                "child.apple-relay.cloudflare.com": "🚀 节点选择",
                "child.cp4.cloudflare.com": "🚀 节点选择",
            }.items():
                with self.subTest(config=config_path.name, exact_only_child=host):
                    self.assertEqual(first_policy(host), policy)

            # The API exception must not move Steam downloads/images or Windows probes to proxy.
            for host, policy in {
                "api.steampowered.com": "🎮 游戏代理",
                "store.steampowered.com": "🎮 游戏代理",
                "steamcommunity.com": "🎮 游戏代理",
                "images.steamusercontent.com": "🎮 游戏直连",
                "cdn.steamusercontent.com": "🎮 游戏直连",
                "cdn.steamcontent.com": "🎮 游戏直连",
                "cdn.steamstatic.com": "🎮 游戏直连",
                "ipv6.msftconnecttest.com": "🎯 全球直连",
                "www.msftconnecttest.com": "🎯 全球直连",
                "dns.msftncsi.com": "🎯 全球直连",
            }.items():
                with self.subTest(config=config_path.name, steam_or_probe=host):
                    self.assertEqual(first_policy(host), policy)

            for host in (
                "smetrics.onetrust.com", "metrics.amd.com", "link.global.amd.com",
                "apac.zendesk.com", "go.zendesk.com", "join.zendesk.com",
                "metrics.nvidia.com", "smetrics.nvidia.com", "stt.nvidia.com",
                "prod.otel.kaizen.nvidia.com",
                "monorail-edge.shopifysvc.com", "stats.shopify.com", "v.shopify.com",
                "error-analytics-production.shopifysvc.com",
                "error-analytics-sessions-production.shopifysvc.com",
                "www.googletagmanager.com",
            ):
                with self.subTest(config=config_path.name, privacy_block=host):
                    self.assertEqual(first_policy(host), "🔒 隐私保护")

            # This exact host must be rejected before broad service routing.
            definitions = validate_rules.parse_custom_group_definitions(
                config_path.read_text(encoding="utf-8").splitlines())
            self.assertNotIn("📊 实验遥测", definitions)
            self.assertLess(
                next(i for i, entry in enumerate(ordered) if entry[1] == "api.oaistatsig.com"),
                next(i for i, entry in enumerate(ordered) if entry[2] == "🤖 OpenAI"))
            self.assertEqual(first_policy("chatgpt.com"), "🤖 OpenAI")
            self.assertEqual(first_policy("api.openai.com"), "🤖 OpenAI")
            self.assertEqual(first_policy("formulae.brew.sh"), "🚀 节点选择")
            self.assertEqual(first_policy("pypi.org"), "🚀 节点选择")
            self.assertEqual(first_policy("files.pythonhosted.org"), "🚀 节点选择")
            self.assertEqual(first_policy("test.pypi.org"), "🎯 全球直连")
            self.assertEqual(first_policy("docs.pythonhosted.org"), "🎯 全球直连")
            self.assertEqual(first_policy("pypi.org.example"), None)
            self.assertEqual(first_policy("files.pythonhosted.org.example"), None)
            self.assertEqual(first_policy("playwright.download.prss.microsoft.com"), "🚀 节点选择")
            self.assertEqual(first_policy("other.prss.microsoft.com"), "🎯 全球直连")
            self.assertLess(self.text.index("/DeveloperCDN.list"), self.text.index("/DeveloperProxy.list"))
            self.assertLess(self.text.index("/DeveloperProxy.list"), self.text.index("/DeveloperDirect.list"))
            self.assertNotIn("/PyPIProxy.list", self.text)
            self.assertEqual(first_policy("gateway.icloud.com"), "🍎 苹果服务")
            self.assertEqual(first_policy("pagead2.googlesyndication.com"), "🛑 广告拦截")
            self.assertEqual(first_policy("www.google-analytics.com"), "🛑 广告拦截")
            self.assertEqual(first_policy("appsgrowthpromo-pa.clients6.google.com"), "REJECT")
            for host in (
                "dl.google.com",
                "drive.google.com", "accounts.google.com", "contacts.google.com", "ogs.google.com",
                "addons-pa.clients6.google.com", "taskassist-pa.clients6.google.com",
                "signaler-pa.clients6.google.com", "peoplestack-pa.clients6.google.com",
                "peoplestackwebexperiments-pa.clients6.google.com",
                "fonts.googleapis.com", "fonts.gstatic.com", "optimizationguide-pa.googleapis.com",
                "child.appsgrowthpromo-pa.clients6.google.com",
            ):
                with self.subTest(config=config_path.name, google_functional_host=host):
                    self.assertEqual(first_policy(host), "🚀 节点选择")
            # Preserve unsubscribe, verification and content flows beside exact telemetry blocks.
            for host in (
                'links.airalo.com',
                'links.iterable.com',
                'email.mckinsey.com',
                'campaigns.techspecs.io',
                'hs-46233949.s.hubspotemail.net',
                'links.warp.dev',
                'app.loops.so',
                '05.emailinboundprocessing.com',
                'unsub.cmail19.com',
                'means.us8.list-manage.com',
                't.daily.dev',
                'us1.clevertap-prod.com',
                'email-marriott.com',
                'pdx1.qualtrics.com',
                'dcic.musvc6.net',
                'email.engagelab.com',
                'link.email.nianticlabs.com',
                'www.unsubscribe.nianticlabs.com',
                'www\\.unsubscribe.nianticlabs.com',
                'link.goat.com',
                'service.mtcaptcha.com',
                'service2.mtcaptcha.com',
                'assets.apollo.io',
                'api.luma.com',
                'luma.com',
                'wise.com',
                'www.meshy.ai',
                'www\\.meshy.ai',
                'cdn.meshy.ai',
                'auth.meshy.ai',
                'cdn.ldstatic.com',
                'www.ozon.ru',
                'www\\.ozon.ru',
                'cdn2.ozone.ru',
                'st.ozone.ru',
                'ak-s.tripcdn.com',
                'academia.edu',
                'www.academia.edu',
                'www\\.academia.edu',
                'c.academia-assets.com',
            ):
                with self.subTest(config=config_path.name, mail_content_host=host):
                    self.assertEqual(first_policy(host), "🚀 节点选择")
            for host in (
                'valnetv3.sentinelpro.com',
                'cdn.promotekit.com',
                'aplo-evnt.com',
                'ubt-sin.tripcdn.com',
                'o4508733888331776.ingest.de.sentry.io',
            ):
                with self.subTest(config=config_path.name, dedicated_tracking_host=host):
                    self.assertEqual(first_policy(host), "REJECT")
            for host in ("other.meshy.ai", "other.ozone.ru", "other.ldstatic.com",
                         "other.iterable.com", "other.cmail19.com", "other.promotekit.com",
                         "other.sentinelpro.com", "other.tripcdn.com"):
                with self.subTest(config=config_path.name, unrelated_service_host=host):
                    self.assertIsNone(first_policy(host))

            # Blocking Cloudflare analytics must preserve challenge and CDN hosts.
            self.assertEqual(first_policy("challenges.cloudflare.com"), "🚀 节点选择")
            self.assertEqual(first_policy("cdnjs.cloudflare.com"), "🚀 节点选择")
            # MonitorControl's legitimate update host must precede the broad ad keyword.
            self.assertEqual(first_policy("monitorcontrol.app"), "🚀 节点选择")
            for host in ("child.monitorcontrol.app", "monitorcontrol.app.example", "monitor.ebay.com"):
                with self.subTest(config=config_path.name, monitor_exception_scope=host):
                    self.assertEqual(first_policy(host), "🛑 广告拦截")

            # The existing Claude suffix precedes the privacy list; retain that policy.
            with self.subTest(config=config_path.name, dedicated_ai="statsig.anthropic.com"):
                self.assertEqual(first_policy("statsig.anthropic.com"), "🎭 Claude")

            for host in (
                "random.zendesk.com", "unverified.onetrust.io", "unverified.onetrust.com",
                "unverified.cookielaw.org", "unverified.jibecdn.com", "unverified.icims.com",
                "unverified.oaistatsig.com",
                *("child." + host for host in expected if host not in exact_only_hosts),
                "other.chub.ai", "charhub.io", "other.charhub.io",
                "static.cloudflareinsights.com.example", "odo.chub.ai.example",
                "other.online-metrix.net", "cnouyi.pizza", "other.cnouyi.pizza",
                "other.consentframework.com", "other.osano.com", "other.servimg.com",
                "2img.net.example", "illipro.net.example", "illiweb.com.example",
                "gateimg.com", "other.gateimg.com", "staticimgs.com", "other.staticimgs.com",
                "wsbridge.com", "other.wsbridge.com", "zudanje.com", "other.zudanje.com",
                "safetrade.com.example",
                "stunprotocol.org", "stunserver2025.stunprotocol.org",
                "syncthing.net", "other.syncthing.net", "stun.syncthing.net.example",
                "twilio.com", "stun.twilio.com", "other.stun.twilio.com",
                "nextcloud.com", "other.nextcloud.com", "stun.nextcloud.com.example",
                "panpno.com", "other.panpno.com", "static.panpno.com.example",
                "gavatar.staticimgs.com.example", "icon.gateimg.com.example",
                "gateio.ws", "other.gateio.ws", "other.prediction-ws.gateio.ws",
                "prediction-ws.gateio.ws.example", "web3-fomox-ws-prod.w3-api.com",
                "nektony.com", "other.nektony.com", "other.apk2.nektony.com",
                "stc.nektony.com.example", "download.nektony.com.example",
                "other.update.videolan.org", "update.videolan.org.example",
                "keka.io", "other.keka.io", "other.update.keka.io",
                "caldis.me", "other.caldis.me", "other.mos.caldis.me",
                "static.gateio.com",
                "other.bsbsb.top", "bsbsb.top.example",
                "other.okx.com.cdn.cloudflare.net", "unrelated.cdn.cloudflare.net",
                "www.okx.com.cdn.cloudflare.net.example",
                "trygravity.ai", "other.trygravity.ai", "humanbehavior.co",
                "other.humanbehavior.co", "cdn.humanbehavior.co.example",
                "deps.dev", "other.deps.dev", "api.deps.dev.example",
                "arin.net", "other.arin.net", "rdap.arin.net.example",
                "martin-riedl.de", "other.martin-riedl.de",
                "ffmpeg.martin-riedl.de.example", "child.ffmpeg.martin-riedl.de",
                "static.rust-lang.org.example", "child.static.rust-lang.org",
                "open-design.ai.example", "other.open-design.ai",
                "child.amr-api.open-design.ai",
                "other.nodejs.org", "nodejs.org.example",
                "playwright.dev", "other.playwright.dev", "cdn.playwright.dev.example",
                "child.cdn.playwright.dev",
                "ipapi.is", "other.ipapi.is", "api.ipapi.is.example",
                "other.ipwho.is", "ipwho.is.example", "geojs.io", "other.geojs.io",
                "convex.cloud", "other.convex.cloud", "child.harmless-tapir-303.convex.cloud",
                "cdn-zlib.sk", "other.cdn-zlib.sk", "child.s3proxy-alp2-covers.cdn-zlib.sk",
                "simpleicons.org", "other.simpleicons.org",
                "other.freebuff.com", "other.codebuff.com", "codebuff.com.example",
                "api.bambulab.com", "artalk.bambulab.com.example",
                "e.bambulab.com.example",
                "child.featureassets.org", "child.prodregistryv2.org", "other.epicgamescdn.com",
                "sunlu.com", "store.sunlu.com", "media.sunlu.com", "www.sunlu.com.example",
                "squarespace-cdn.com", "other.squarespace-cdn.com",
                "images.squarespace-cdn.com.example",
                "other.readthedocs.io", "btrfs.readthedocs.io.example",
                "jquery.com", "other.jquery.com", "code.jquery.com.example",
                "other.evoxt.com", "evoxt.com.example", "console.evoxt.com.example",
                "other.novixlink.com", "novixlink.com.example", "chat.novixlink.com.example",
                "documentfoundation.org", "other.documentfoundation.org",
                "download.documentfoundation.org.example", "iu13.net", "other.iu13.net",
                "mirrors.iu13.net.example", "other.updatest.app", "updatest.app.example",
                "nousresearch.com", "unverified.nousresearch.com",
                "child.hermes-assets.nousresearch.com", "hermes-assets.nousresearch.com.example",
                "eu.openrouter.ai", "us.openrouter.ai", "api.openrouter.ai",
                "openrouter.ai.example",
                "parallel.ai", "api.parallel.ai", "search.parallel.ai.example",
                "macrocosmos.ai", "unverified.macrocosmos.ai",
                "fra1.digitaloceanspaces.com", "sgp1.digitaloceanspaces.com",
                "unverified.ams3.digitaloceanspaces.com", "unverified.crunchdao.com",
                "api.desearch.ai", "unverified.gigabyte.com", "docs.astral.sh",
                "another.png",
                "brew.sh", "docs.brew.sh", "unverified.brew.sh", "analytics.brew.sh.example",
                "fonts.net", "other.fonts.net", "fast.fonts.net.example",
                "other.computerhistory.org", "fallout.wiki", "other.fallout.wiki",
                "unverified.commandcode.ai", "commandcode.ai.example",
                "api.commandcode.ai.example", "pullpush.io", "other.pullpush.io",
                "jina.ai", "s.jina.ai", "api.jina.ai",
                "other.linustechtips.com", "developer.nvidia.com", "other.nvidia.com",
                "ota-downloads.nvidia.com", "ota.nvidia.com.example",
                "keebtalk.com", "other.keebtalk.com", "www.keebtalk.com.example",
                "shopify.com", "other.shopify.com", "cdn.shopify.com.example",
                "www.easylist.to", "easylist.to.example",
                "blender.org", "www.blender.org", "download.blender.org.example",
                "www.cua.ai", "api.cua.ai", "run.cua.ai", "auth.cua.ai", "cua.ai.example",
                "api.models.dev", "models.dev.example", "posthog.com", "other.posthog.com",
                "www.aistacknav.com", "en.aistacknav.com", "geo.aistacknav.com",
                "aistacknav.com.example",
                "eufymake.com", "other.eufymake.com", "wiki.eufymake.com.example",
                "www.openrgb.org", "other.openrgb.org", "openrgb.org.example",
                "sstats.adobe.com.example",
                "paradox-interactive.com", "unverified.paradox-interactive.com",
                "paradoxinteractive.com", "unverified.paradoxinteractive.com",
                "paradoxplaza.com", "unverified.paradoxplaza.com",
                "rog-live-service.asus.com.example", "unverified.asus.com",
                "certum.pl", "unverified.certum.pl", "certum.eu", "unverified.certum.eu",
                "sectigo.com", "unverified.sectigo.com", "lencr.org", "unverified.c.lencr.org",
                "usertrust.com", "unverified.usertrust.com", "ocsp.usertrust.com.example",
                "comodoca.com", "unverified.comodoca.com", "ocsp.comodoca.com.example",
                "apple-dns.net", "unverified.apple-dns.net", "child.gateway.fe2.apple-dns.net",
                "gateway.fe2.apple-dns.net.example", "unverified.fastly-edge.com",
                "child.apple-relay.fastly-edge.com", "apple-relay.fastly-edge.com.example",
                "wasabisys.com", "s3.us-east-1.wasabisys.com", "s3.ap-northeast-1.wasabisys.com",
                "unverified.s3.us-west-1.wasabisys.com",
            ):
                with self.subTest(config=config_path.name, unverified_host=host):
                    self.assertIsNone(first_policy(host))


if __name__ == "__main__":
    unittest.main()
