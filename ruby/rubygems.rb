# RubyGems MCP server (stdio transport).
# Pure Ruby stdlib only: speaks MCP over newline-delimited JSON-RPC,
# tools backed by the public RubyGems API (no key, read-only).
require "json"
require "net/http"
require "uri"

def api_get(path, params = {})
  uri = URI("https://rubygems.org#{path}")
  uri.query = URI.encode_www_form(params) unless params.empty?
  http = Net::HTTP.new(uri.host, uri.port)
  http.use_ssl = true
  http.open_timeout = 10
  http.read_timeout = 15
  res = http.get(uri.request_uri, "User-Agent" => "rubygems-mcp/0.1.0")
  raise "RubyGems answered #{res.code}" unless res.is_a?(Net::HTTPSuccess)
  JSON.parse(res.body)
end

def text(str)
  { "content" => [{ "type" => "text", "text" => str }] }
end

TOOLS = [
  {
    "name" => "gem_search",
    "description" => "Search RubyGems by name. Returns matching gems with latest version, download count, and short description.",
    "inputSchema" => {
      "type" => "object",
      "properties" => { "query" => { "type" => "string", "description" => "Gem name or keyword to search for" } },
      "required" => ["query"],
    },
  },
  {
    "name" => "gem_info",
    "description" => "Full details for one gem: description, authors, homepage, licenses, dependencies, download counts.",
    "inputSchema" => {
      "type" => "object",
      "properties" => { "name" => { "type" => "string", "description" => "Exact gem name" } },
      "required" => ["name"],
    },
  },
  {
    "name" => "gem_versions",
    "description" => "Recent released versions of a gem, newest first (number, date, prerelease flag).",
    "inputSchema" => {
      "type" => "object",
      "properties" => { "name" => { "type" => "string", "description" => "Exact gem name" } },
      "required" => ["name"],
    },
  },
].freeze

def call_tool(name, args)
  case name
  when "gem_search"
    gems = api_get("/api/v1/search.json", :query => args["query"].to_s)
    lines = gems.first(10).map do |g|
      "#{g["name"]} #{g["version"]} (#{g["downloads"]} downloads) - #{g["info"].to_s[0, 160]}"
    end
    return text("No gems found for #{args["query"].inspect}") if lines.empty?
    text(lines.join("\n"))
  when "gem_info"
    g = api_get("/api/v1/gems/#{URI.encode_www_form_component(args["name"].to_s)}.json")
    deps = (g["dependencies"] || {})["runtime"] || []
    text([
      "#{g["name"]} #{g["version"]}",
      g["info"].to_s,
      "authors: #{Array(g["authors"]).join(", ")}",
      "homepage: #{g["homepage_uri"]}",
      "licenses: #{Array(g["licenses"]).join(", ")}",
      "downloads: #{g["downloads"]}",
      "runtime deps: #{deps.map { |d| "#{d["name"]} #{d["requirements"]}" }.join(", ")}",
    ].join("\n"))
  when "gem_versions"
    vers = api_get("/api/v1/versions/#{URI.encode_www_form_component(args["name"].to_s)}.json")
    lines = vers.first(10).map do |v|
      pre = v["prerelease"] ? " (prerelease)" : ""
      "#{v["number"]} - #{v["built_at"].to_s[0, 10]}#{pre}"
    end
    text(lines.join("\n"))
  else
    { "error" => "unknown tool #{name}" }
  end
rescue StandardError => e
  { "error" => e.message }
end

$stdout.sync = true
while (line = $stdin.gets)
  line = line.strip
  next if line.empty?
  begin
    msg = JSON.parse(line)
  rescue JSON::ParserError
    next
  end
  id = msg["id"]
  result =
    case msg["method"]
    when "initialize"
      {
        "protocolVersion" => msg.dig("params", "protocolVersion") || "2024-11-05",
        "capabilities" => { "tools" => {} },
        "serverInfo" => { "name" => "rubygems", "version" => "0.1.0" },
      }
    when "tools/list"
      { "tools" => TOOLS }
    when "tools/call"
      out = call_tool(msg.dig("params", "name").to_s, msg.dig("params", "arguments") || {})
      if out.key?("error")
        { "content" => [{ "type" => "text", "text" => "Error: #{out["error"]}" }], "isError" => true }
      else
        out
      end
    when "ping"
      {}
    else
      nil
    end
  # Notifications carry no id: answer nothing.
  next if id.nil?
  if result.nil?
    $stdout.puts(JSON.generate({ "jsonrpc" => "2.0", "id" => id,
                                 "error" => { "code" => -32601, "message" => "method not found" } }))
  else
    $stdout.puts(JSON.generate({ "jsonrpc" => "2.0", "id" => id, "result" => result }))
  end
end
