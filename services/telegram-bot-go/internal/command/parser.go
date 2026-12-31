// Package command parses the owner's Telegram commands (contracts/telegram-bot-webhook.md §2).
// Arguments are validated here, so analytics-py only receives well-formed requests.
package command

import (
	"regexp"
	"strconv"
	"strings"
	"unicode/utf8"
)

// Kind tells what a message asks for.
type Kind int

const (
	// Usage is any other text, or a command with invalid arguments.
	Usage Kind = iota
	// Price compares live prices of a game.
	Price
	// WatchListing registers a storefront listing with a target price.
	WatchListing
)

const (
	maxQueryRunes  = 120
	maxTargetCents = 2147483647 // PostgreSQL INTEGER
)

var (
	// The input is whitespace-normalized first, so a single space separates the arguments.
	commandPattern = regexp.MustCompile(`(?i)^/(price|preco|preço|watch)(?:@[A-Za-z0-9_]{1,64})?(?: (.*))?$`)
	targetPattern  = regexp.MustCompile(`^[0-9]{1,10}$`)

	externalIDPatterns = map[string]*regexp.Regexp{
		"steam": regexp.MustCompile(`^[1-9][0-9]{0,9}$`),
		"gog":   regexp.MustCompile(`^[1-9][0-9]{0,11}$`),
		"epic":  regexp.MustCompile(`^[a-z0-9][a-z0-9-]{0,127}$`),
	}
)

// Watch holds the validated arguments of /watch. TargetPriceCents is in integer cents.
type Watch struct {
	Storefront       string
	ExternalID       string
	Currency         string
	TargetPriceCents int64
}

// Command is a parsed message. Query is set for Price and Watch for WatchListing.
type Command struct {
	Kind  Kind
	Query string
	Watch Watch
}

// Parse never fails: anything that is not a valid command is Usage.
func Parse(text string) Command {
	match := commandPattern.FindStringSubmatch(strings.Join(strings.Fields(text), " "))
	if match == nil {
		return Command{Kind: Usage}
	}
	if strings.EqualFold(match[1], "watch") {
		return parseWatch(match[2])
	}
	if length := utf8.RuneCountInString(match[2]); length < 1 || length > maxQueryRunes {
		return Command{Kind: Usage}
	}
	return Command{Kind: Price, Query: match[2]}
}

func parseWatch(args string) Command {
	parts := strings.Fields(args)
	if len(parts) != 4 {
		return Command{Kind: Usage}
	}
	storefront, externalID, currency := strings.ToLower(parts[0]), parts[1], strings.ToUpper(parts[2])
	pattern, known := externalIDPatterns[storefront]
	if !known || !pattern.MatchString(externalID) || (currency != "BRL" && currency != "USD") || !targetPattern.MatchString(parts[3]) {
		return Command{Kind: Usage}
	}
	target, err := strconv.ParseInt(parts[3], 10, 64)
	if err != nil || target > maxTargetCents {
		return Command{Kind: Usage}
	}
	return Command{Kind: WatchListing, Watch: Watch{
		Storefront: storefront, ExternalID: externalID, Currency: currency, TargetPriceCents: target,
	}}
}
