// Copyright (c) 2026 meeDIA
// SPDX-License-Identifier: Apache-2.0
//! CLDR data for Blitnoï's internationalization (`docs/specs/speci_issue_1353.md`),
//! from ICU4X's compiled data: plural rules, the formatting of numbers,
//! percentages, currencies, dates and times, the names of locales in their
//! own language, and their direction. `blitnoi._cldr` calls these functions;
//! they take BCP 47 tags that `blitnoi._i18n` has already normalized, and
//! numbers as decimal strings it has already rounded.

use icu::datetime::DateTimeFormatter;
use icu::datetime::fieldsets::{T, YMD, YMDE, YMDET, YMDT};
use icu::datetime::input::{Date, DateTime, Time};
use icu::datetime::options::TimePrecision;
use icu::decimal::DecimalFormatter;
use icu::decimal::input::Decimal;
use icu::decimal::options::{DecimalFormatterOptions, GroupingStrategy};
use icu::locale::{Locale, LocaleDirectionality};
use icu::plurals::{PluralCategory, PluralRules};
use icu_experimental::dimension::currency::CurrencyType;
use icu_experimental::dimension::currency::formatter::CurrencyFormatter;
use icu_experimental::dimension::currency::options::CurrencyFormatterOptions;
use icu_experimental::dimension::percent::formatter::PercentFormatter;
use icu_experimental::dimension::percent::options::PercentFormatterOptions;
use icu_experimental::displaynames::DisplayNamesOptions;
use icu_experimental::displaynames::multi::LocaleDisplayNamesFormatter;
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;

#[expect(
    clippy::map_err_ignore,
    reason = "the message says all the caller needs: the parser's error adds nothing"
)]
fn locale(tag: &str) -> PyResult<Locale> {
    tag.parse()
        .map_err(|_| PyValueError::new_err(format!("'{tag}' is not a valid language tag")))
}

fn cardinal_rules(tag: &str) -> PyResult<PluralRules> {
    PluralRules::try_new_cardinal((&locale(tag)?).into())
        .map_err(|error| PyValueError::new_err(format!("no plural rules for '{tag}': {error}")))
}

/// The plural categories of a locale, in CLDR's order: zero, one, two, few,
/// many, other.
fn categories(rules: &PluralRules) -> Vec<PluralCategory> {
    rules.categories().collect()
}

/// How many plural forms a locale has: the length of a tuple of plural forms
/// given to `add_translations`.
#[pyfunction]
fn cldr_plural_count(tag: &str) -> PyResult<usize> {
    Ok(categories(&cardinal_rules(tag)?).len())
}

/// The index, among the locale's plural categories, of the category of `n`.
#[pyfunction]
fn cldr_plural_index(tag: &str, n: i64) -> PyResult<usize> {
    let rules = cardinal_rules(tag)?;
    let category = rules.category_for(n.unsigned_abs());
    Ok(categories(&rules)
        .iter()
        .position(|known| *known == category)
        .unwrap_or(0))
}

fn data_error(what: &str, tag: &str, error: impl std::fmt::Display) -> PyErr {
    PyValueError::new_err(format!("no {what} for '{tag}': {error}"))
}

#[expect(
    clippy::map_err_ignore,
    reason = "the message says all the caller needs: the parser's error adds nothing"
)]
fn decimal(value: &str) -> PyResult<Decimal> {
    value
        .parse()
        .map_err(|_| PyValueError::new_err(format!("'{value}' is not a decimal number")))
}

/// A number, as the locale writes it: `value` is a decimal string with the
/// fraction digits to show; `grouping` says whether to separate thousands.
#[pyfunction]
fn cldr_format_number(tag: &str, value: &str, grouping: bool) -> PyResult<String> {
    let mut options = DecimalFormatterOptions::default();
    options.grouping_strategy = Some(if grouping {
        GroupingStrategy::Auto
    } else {
        GroupingStrategy::Never
    });
    let formatter = DecimalFormatter::try_new((&locale(tag)?).into(), options)
        .map_err(|error| data_error("number format", tag, error))?;
    Ok(formatter.format(&decimal(value)?).to_string())
}

/// A percentage: `value` is already in percent, rounded.
#[pyfunction]
fn cldr_format_percent(tag: &str, value: &str) -> PyResult<String> {
    let formatter =
        PercentFormatter::try_new((&locale(tag)?).into(), PercentFormatterOptions::default())
            .map_err(|error| data_error("percent format", tag, error))?;
    Ok(formatter.format(&decimal(value)?).to_string())
}

/// An amount of `currency`, an ISO 4217 code, with its symbol.
#[pyfunction]
fn cldr_format_currency(tag: &str, value: &str, currency: &str) -> PyResult<String> {
    #[expect(
        clippy::map_err_ignore,
        reason = "the message says all the caller needs: the parser's error adds nothing"
    )]
    let code = CurrencyType::try_from_str(&currency.to_ascii_lowercase())
        .map_err(|_| PyValueError::new_err(format!("'{currency}' is not a currency code")))?;
    let formatter = CurrencyFormatter::try_new_symbol(
        (&locale(tag)?).into(),
        code,
        CurrencyFormatterOptions::default(),
    )
    .map_err(|error| data_error("currency format", tag, error))?;
    Ok(formatter.format_fixed_decimal(&decimal(value)?).to_string())
}

fn date(year: i32, month: u8, day: u8) -> PyResult<Date<icu::calendar::Iso>> {
    Date::try_new_iso(year, month, day).map_err(|error| PyValueError::new_err(error.to_string()))
}

fn time(hour: u8, minute: u8, second: u8) -> PyResult<Time> {
    Time::try_new(hour, minute, second, 0).map_err(|error| PyValueError::new_err(error.to_string()))
}

/// Seconds show from the medium style on, as in CLDR's time formats.
fn precision(style: &str) -> TimePrecision {
    if style == "short" {
        TimePrecision::Minute
    } else {
        TimePrecision::Second
    }
}

/// A date, in a style: short, medium, long, or full, with the weekday.
#[pyfunction]
fn cldr_format_date(tag: &str, year: i32, month: u8, day: u8, style: &str) -> PyResult<String> {
    let prefs = (&locale(tag)?).into();
    let value = date(year, month, day)?;
    let formatted = match style {
        "short" => {
            DateTimeFormatter::try_new(prefs, YMD::short()).map(|f| f.format(&value).to_string())
        }
        "medium" => {
            DateTimeFormatter::try_new(prefs, YMD::medium()).map(|f| f.format(&value).to_string())
        }
        "long" => {
            DateTimeFormatter::try_new(prefs, YMD::long()).map(|f| f.format(&value).to_string())
        }
        _ => DateTimeFormatter::try_new(prefs, YMDE::long()).map(|f| f.format(&value).to_string()),
    };
    formatted.map_err(|error| data_error("date format", tag, error))
}

/// A time of day, in a style; seconds from the medium style on.
#[pyfunction]
fn cldr_format_time(tag: &str, hour: u8, minute: u8, second: u8, style: &str) -> PyResult<String> {
    let prefs = (&locale(tag)?).into();
    let value = time(hour, minute, second)?;
    let fields = match style {
        "short" => T::short(),
        "medium" => T::medium(),
        _ => T::long(),
    }
    .with_time_precision(precision(style));
    DateTimeFormatter::try_new(prefs, fields)
        .map(|formatter| formatter.format(&value).to_string())
        .map_err(|error| data_error("time format", tag, error))
}

/// A date and a time of day, in a style.
#[expect(
    clippy::too_many_arguments,
    reason = "the parameters are the keyword arguments Python passes"
)]
#[pyfunction]
fn cldr_format_datetime(
    tag: &str,
    year: i32,
    month: u8,
    day: u8,
    hour: u8,
    minute: u8,
    second: u8,
    style: &str,
) -> PyResult<String> {
    let prefs = (&locale(tag)?).into();
    let value = DateTime {
        date: date(year, month, day)?,
        time: time(hour, minute, second)?,
    };
    let seconds = precision(style);
    let formatted = match style {
        "short" => DateTimeFormatter::try_new(prefs, YMDT::short().with_time_precision(seconds))
            .map(|f| f.format(&value).to_string()),
        "medium" => DateTimeFormatter::try_new(prefs, YMDT::medium().with_time_precision(seconds))
            .map(|f| f.format(&value).to_string()),
        "long" => DateTimeFormatter::try_new(prefs, YMDT::long().with_time_precision(seconds))
            .map(|f| f.format(&value).to_string()),
        _ => DateTimeFormatter::try_new(prefs, YMDET::long().with_time_precision(seconds))
            .map(|f| f.format(&value).to_string()),
    };
    formatted.map_err(|error| data_error("date and time format", tag, error))
}

/// The name of a locale in its own language: "français (France)".
#[pyfunction]
fn cldr_autonym(tag: &str) -> PyResult<String> {
    let locale = locale(tag)?;
    let formatter =
        LocaleDisplayNamesFormatter::try_new((&locale).into(), DisplayNamesOptions::default())
            .map_err(|error| data_error("locale names", tag, error))?;
    Ok(formatter.of(&locale).into_owned())
}

/// Whether the locale's script is written from right to left.
#[pyfunction]
fn cldr_is_right_to_left(tag: &str) -> PyResult<bool> {
    // The extended data, as the page's direction uses (docs/specs/speci_issue_552.md, FR-5).
    Ok(LocaleDirectionality::new_extended().is_right_to_left(&locale(tag)?.id))
}

pub(crate) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(cldr_plural_count, m)?)?;
    m.add_function(wrap_pyfunction!(cldr_plural_index, m)?)?;
    m.add_function(wrap_pyfunction!(cldr_format_number, m)?)?;
    m.add_function(wrap_pyfunction!(cldr_format_percent, m)?)?;
    m.add_function(wrap_pyfunction!(cldr_format_currency, m)?)?;
    m.add_function(wrap_pyfunction!(cldr_format_date, m)?)?;
    m.add_function(wrap_pyfunction!(cldr_format_time, m)?)?;
    m.add_function(wrap_pyfunction!(cldr_format_datetime, m)?)?;
    m.add_function(wrap_pyfunction!(cldr_autonym, m)?)?;
    m.add_function(wrap_pyfunction!(cldr_is_right_to_left, m)?)?;
    Ok(())
}
