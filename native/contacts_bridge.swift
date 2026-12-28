import Contacts
import Foundation

// MARK: - Data Transfer Models

struct LabeledValueDTO: Codable {
    let label: String
    let value: String
}

struct PostalAddressDTO: Codable {
    let label: String
    let street: String
    let city: String
    let state: String
    let postal_code: String
    let country: String
    let iso_country_code: String
}

struct SocialProfileDTO: Codable {
    let label: String
    let service: String
    let username: String
    let url: String
}

struct BirthdayDTO: Codable {
    let year: Int?
    let month: Int
    let day: Int
}

struct ContactDTO: Codable {
    let id: String
    let first_name: String
    let middle_name: String
    let last_name: String
    let name_prefix: String
    let name_suffix: String
    let full_name: String
    let nickname: String
    let company: String
    let job_title: String
    let department: String
    let phones: [LabeledValueDTO]
    let emails: [LabeledValueDTO]
    let addresses: [PostalAddressDTO]
    let birthday: BirthdayDTO?
    let note: String
    let urls: [LabeledValueDTO]
    let social_profiles: [SocialProfileDTO]
}

struct ExportPayload: Codable {
    let contacts: [ContactDTO]
    let count: Int
    let notes_accessible: Bool
    let containers: [ContainerDTO]
    let icloud_likely: Bool
    let warnings: [String]
}

struct ContainerDTO: Codable {
    let id: String
    let name: String
    let type: String
}

struct StatusPayload: Codable {
    let authorized: Bool
    let authorization_status: String
    let contact_count: Int?
    let notes_accessible: Bool?
    let containers: [ContainerDTO]
    let icloud_likely: Bool
    let message: String
}

struct MergeRequestPayload: Codable {
    let keep_id: String
    let remove_id: String
    let updated_fields: ContactDTO
    let update_notes: Bool?
}

struct ErrorPayload: Codable {
    let error: String
    let code: String
    let hint: String?
}

struct ActionResultPayload: Codable {
    let ok: Bool
    let message: String
    let warnings: [String]
    let count: Int?
    let notes_accessible: Bool?
}

// MARK: - Helpers

func writeJSON<T: Encodable>(_ value: T) {
    let encoder = JSONEncoder()
    encoder.outputFormatting = [.prettyPrinted, .sortedKeys]
    do {
        let data = try encoder.encode(value)
        FileHandle.standardOutput.write(data)
        FileHandle.standardOutput.write(Data("\n".utf8))
    } catch {
        emitError("Failed to encode JSON output: \(error.localizedDescription)", code: "encode_error", hint: nil, exitCode: 1)
    }
}

func emitError(_ message: String, code: String, hint: String? = nil, exitCode: Int32 = 1) -> Never {
    let payload = ErrorPayload(error: message, code: code, hint: hint)
    let encoder = JSONEncoder()
    encoder.outputFormatting = [.prettyPrinted, .sortedKeys]
    if let data = try? encoder.encode(payload) {
        FileHandle.standardError.write(data)
        FileHandle.standardError.write(Data("\n".utf8))
    } else {
        let fallback = "{\"error\":\"\(message)\",\"code\":\"\(code)\"}\n"
        FileHandle.standardError.write(Data(fallback.utf8))
    }
    exit(exitCode)
}

func permissionHint() -> String {
    return "Grant Contacts access in: System Settings → Privacy & Security → Contacts. Enable Terminal (or your controlling app such as iTerm, Warp, or VS Code), then re-run this command."
}

func statusString(_ status: CNAuthorizationStatus) -> String {
    switch status {
    case .notDetermined: return "not_determined"
    case .restricted: return "restricted"
    case .denied: return "denied"
    case .authorized: return "authorized"
    @unknown default: return "unknown"
    }
}

func containerTypeString(_ type: CNContainerType) -> String {
    switch type {
    case .unassigned: return "unassigned"
    case .local: return "local"
    case .exchange: return "exchange"
    case .cardDAV: return "carddav"
    @unknown default: return "unknown"
    }
}

func cleanLabel(_ rawLabel: String?) -> String {
    guard let rawLabel = rawLabel, !rawLabel.isEmpty else { return "" }
    return CNLabeledValue<NSString>.localizedString(forLabel: rawLabel)
}

func mapRawLabel(_ label: String, defaultLabel: String = CNLabelOther) -> String {
    let trimmed = label.trimmingCharacters(in: .whitespacesAndNewlines)
    if trimmed.isEmpty { return defaultLabel }
    switch trimmed.lowercased() {
    case "home": return CNLabelHome
    case "work": return CNLabelWork
    case "other": return CNLabelOther
    case "mobile": return CNLabelPhoneNumberMobile
    case "iphone": return CNLabelPhoneNumberiPhone
    case "main": return CNLabelPhoneNumberMain
    case "home fax", "homefax": return CNLabelPhoneNumberHomeFax
    case "work fax", "workfax": return CNLabelPhoneNumberWorkFax
    case "pager": return CNLabelPhoneNumberPager
    case "homepage", "home page": return CNLabelURLAddressHomePage
    default: return trimmed
    }
}

func baseKeys(includeNotes: Bool, includeVCard: Bool = true) -> [CNKeyDescriptor] {
    var keys: [CNKeyDescriptor] = [
        CNContactIdentifierKey as CNKeyDescriptor,
        CNContactTypeKey as CNKeyDescriptor,
        CNContactNamePrefixKey as CNKeyDescriptor,
        CNContactGivenNameKey as CNKeyDescriptor,
        CNContactMiddleNameKey as CNKeyDescriptor,
        CNContactFamilyNameKey as CNKeyDescriptor,
        CNContactNameSuffixKey as CNKeyDescriptor,
        CNContactNicknameKey as CNKeyDescriptor,
        CNContactOrganizationNameKey as CNKeyDescriptor,
        CNContactJobTitleKey as CNKeyDescriptor,
        CNContactDepartmentNameKey as CNKeyDescriptor,
        CNContactPhoneNumbersKey as CNKeyDescriptor,
        CNContactEmailAddressesKey as CNKeyDescriptor,
        CNContactPostalAddressesKey as CNKeyDescriptor,
        CNContactBirthdayKey as CNKeyDescriptor,
        CNContactUrlAddressesKey as CNKeyDescriptor,
        CNContactSocialProfilesKey as CNKeyDescriptor,
        CNContactFormatter.descriptorForRequiredKeys(for: .fullName),
    ]
    if includeVCard {
        keys.append(CNContactVCardSerialization.descriptorForRequiredKeys())
    }
    if includeNotes {
        keys.append(CNContactNoteKey as CNKeyDescriptor)
    }
    return keys
}

func toDTO(_ contact: CNContact, includeNotes: Bool) -> ContactDTO {
    let formattedName = CNContactFormatter.string(from: contact, style: .fullName) ?? ""
    let phones = contact.phoneNumbers.map { item in
        LabeledValueDTO(label: cleanLabel(item.label), value: item.value.stringValue)
    }
    let emails = contact.emailAddresses.map { item in
        LabeledValueDTO(label: cleanLabel(item.label), value: String(item.value))
    }
    let addresses = contact.postalAddresses.map { item in
        let addr = item.value
        return PostalAddressDTO(
            label: cleanLabel(item.label),
            street: addr.street,
            city: addr.city,
            state: addr.state,
            postal_code: addr.postalCode,
            country: addr.country,
            iso_country_code: addr.isoCountryCode
        )
    }
    var birthdayDTO: BirthdayDTO? = nil
    if let bday = contact.birthday, let month = bday.month, let day = bday.day {
        let validYear: Int? = (bday.year != nil && bday.year != NSDateComponentUndefined) ? bday.year : nil
        birthdayDTO = BirthdayDTO(year: validYear, month: month, day: day)
    }
    let urls = contact.urlAddresses.map { item in
        LabeledValueDTO(label: cleanLabel(item.label), value: String(item.value))
    }
    let socials = contact.socialProfiles.map { item in
        let sp = item.value
        return SocialProfileDTO(
            label: cleanLabel(item.label),
            service: sp.service,
            username: sp.username,
            url: sp.urlString
        )
    }
    let noteText: String
    if includeNotes && contact.isKeyAvailable(CNContactNoteKey) {
        noteText = contact.note
    } else {
        noteText = ""
    }

    return ContactDTO(
        id: contact.identifier,
        first_name: contact.givenName,
        middle_name: contact.middleName,
        last_name: contact.familyName,
        name_prefix: contact.namePrefix,
        name_suffix: contact.nameSuffix,
        full_name: formattedName,
        nickname: contact.nickname,
        company: contact.organizationName,
        job_title: contact.jobTitle,
        department: contact.departmentName,
        phones: phones,
        emails: emails,
        addresses: addresses,
        birthday: birthdayDTO,
        note: noteText,
        urls: urls,
        social_profiles: socials
    )
}

func isNotesEntitlementError(_ error: Error) -> Bool {
    let nsError = error as NSError
    if nsError.domain == CNErrorDomain && nsError.code == CNError.Code.unauthorizedKeys.rawValue {
        return true
    }
    let desc = nsError.localizedDescription.lowercased()
    return desc.contains("note") && (desc.contains("entitlement") || desc.contains("unauthorized") || desc.contains("denied"))
}

func ensureAuthorized(store: CNContactStore, promptIfNeeded: Bool) -> Bool {
    let status = CNContactStore.authorizationStatus(for: .contacts)
    if status == .authorized {
        return true
    }
    if status == .notDetermined && promptIfNeeded {
        let semaphore = DispatchSemaphore(value: 0)
        var grantedResult = false
        store.requestAccess(for: .contacts) { granted, _ in
            grantedResult = granted
            semaphore.signal()
        }
        semaphore.wait()
        return grantedResult
    }
    return false
}

func fetchContainers(store: CNContactStore) -> ([ContainerDTO], Bool) {
    do {
        let raw = try store.containers(matching: nil)
        var dtos: [ContainerDTO] = []
        var icloudLikely = false
        for container in raw {
            let typeStr = containerTypeString(container.type)
            let nameLower = container.name.lowercased()
            if container.type == .cardDAV || nameLower.contains("icloud") {
                icloudLikely = true
            }
            dtos.append(ContainerDTO(id: container.identifier, name: container.name, type: typeStr))
        }
        return (dtos, icloudLikely)
    } catch {
        return ([], false)
    }
}

func fetchAllContacts(store: CNContactStore) throws -> ([CNContact], Bool, [String]) {
    var warnings: [String] = []
    func runFetch(includeNotes: Bool) throws -> [CNContact] {
        var collected: [CNContact] = []
        let request = CNContactFetchRequest(keysToFetch: baseKeys(includeNotes: includeNotes))
        request.unifyResults = true
        try store.enumerateContacts(with: request) { contact, _ in
            collected.append(contact)
        }
        return collected
    }

    do {
        let contacts = try runFetch(includeNotes: true)
        return (contacts, true, warnings)
    } catch {
        if isNotesEntitlementError(error) {
            warnings.append("macOS restricted direct reading of contact notes (missing entitlement). All other fields were read safely.")
            let contacts = try runFetch(includeNotes: false)
            return (contacts, false, warnings)
        }
        throw error
    }
}

// MARK: - Commands

let args = Array(CommandLine.arguments.dropFirst())
guard let command = args.first else {
    emitError("Missing subcommand.", code: "usage", hint: "Valid commands: status, check-permission, export-json, export-vcf <path>, apply-merge, import-vcf <path>")
}

let store = CNContactStore()

switch command {
case "check-permission":
    let granted = ensureAuthorized(store: store, promptIfNeeded: true)
    let status = CNContactStore.authorizationStatus(for: .contacts)
    let (containers, icloudLikely) = granted ? fetchContainers(store: store) : ([], false)
    let payload = StatusPayload(
        authorized: granted,
        authorization_status: statusString(status),
        contact_count: nil,
        notes_accessible: nil,
        containers: containers,
        icloud_likely: icloudLikely,
        message: granted ? "Contacts access granted." : permissionHint()
    )
    writeJSON(payload)
    if !granted { exit(2) }

case "status":
    let status = CNContactStore.authorizationStatus(for: .contacts)
    let authorized = (status == .authorized)
    if !authorized {
        let payload = StatusPayload(
            authorized: false,
            authorization_status: statusString(status),
            contact_count: nil,
            notes_accessible: nil,
            containers: [],
            icloud_likely: false,
            message: permissionHint()
        )
        writeJSON(payload)
        exit(0)
    }
    let (containers, icloudLikely) = fetchContainers(store: store)
    do {
        let (contacts, notesOK, _) = try fetchAllContacts(store: store)
        let payload = StatusPayload(
            authorized: true,
            authorization_status: statusString(status),
            contact_count: contacts.count,
            notes_accessible: notesOK,
            containers: containers,
            icloud_likely: icloudLikely,
            message: "Contacts database is accessible."
        )
        writeJSON(payload)
    } catch {
        emitError("Unable to read Contacts: \(error.localizedDescription)", code: "read_error", hint: permissionHint())
    }

case "export-json":
    if !ensureAuthorized(store: store, promptIfNeeded: true) {
        emitError("Access to Apple Contacts is not authorized.", code: "permission_denied", hint: permissionHint(), exitCode: 2)
    }
    let (containers, icloudLikely) = fetchContainers(store: store)
    do {
        let (contacts, notesOK, warnings) = try fetchAllContacts(store: store)
        let dtos = contacts.map { toDTO($0, includeNotes: notesOK) }
        let payload = ExportPayload(
            contacts: dtos,
            count: dtos.count,
            notes_accessible: notesOK,
            containers: containers,
            icloud_likely: icloudLikely,
            warnings: warnings
        )
        writeJSON(payload)
    } catch {
        emitError("Failed to export contacts: \(error.localizedDescription)", code: "export_error", hint: permissionHint())
    }

case "export-vcf":
    guard args.count >= 2 else {
        emitError("Missing output path for export-vcf.", code: "usage", hint: "Usage: contacts-bridge export-vcf <output.vcf>")
    }
    let outputPath = args[1]
    if !ensureAuthorized(store: store, promptIfNeeded: true) {
        emitError("Access to Apple Contacts is not authorized.", code: "permission_denied", hint: permissionHint(), exitCode: 2)
    }
    do {
        let (contacts, notesOK, warnings) = try fetchAllContacts(store: store)
        let vcardData = try CNContactVCardSerialization.data(with: contacts)
        let url = URL(fileURLWithPath: outputPath)
        try vcardData.write(to: url, options: .atomic)
        // Restrict permissions to owner read/write (0600)
        try FileManager.default.setAttributes([.posixPermissions: 0o600], ofItemAtPath: outputPath)
        writeJSON(ActionResultPayload(
            ok: true,
            message: "Exported vCard backup successfully.",
            warnings: warnings,
            count: contacts.count,
            notes_accessible: notesOK
        ))
    } catch {
        emitError("Failed to export vCard backup: \(error.localizedDescription)", code: "backup_error", hint: nil)
    }

case "apply-merge":
    if !ensureAuthorized(store: store, promptIfNeeded: true) {
        emitError("Access to Apple Contacts is not authorized.", code: "permission_denied", hint: permissionHint(), exitCode: 2)
    }
    let stdinData = FileHandle.standardInput.readDataToEndOfFile()
    guard !stdinData.isEmpty else {
        emitError("No merge payload received on stdin.", code: "usage", hint: nil)
    }
    let decoder = JSONDecoder()
    guard let request = try? decoder.decode(MergeRequestPayload.self, from: stdinData) else {
        emitError("Invalid JSON merge payload.", code: "invalid_payload", hint: nil)
    }
    if request.keep_id == request.remove_id {
        emitError("keep_id and remove_id must differ.", code: "invalid_payload", hint: nil)
    }

    var warnings: [String] = []
    var includeNotes = (request.update_notes ?? true)
    var keepContact: CNContact?
    var removeContact: CNContact?

    func loadPair(notes: Bool) throws -> (CNContact, CNContact) {
        let keys = baseKeys(includeNotes: notes, includeVCard: false)
        let k = try store.unifiedContact(withIdentifier: request.keep_id, keysToFetch: keys)
        let r = try store.unifiedContact(withIdentifier: request.remove_id, keysToFetch: keys)
        return (k, r)
    }

    do {
        let pair = try loadPair(notes: includeNotes)
        keepContact = pair.0
        removeContact = pair.1
    } catch {
        if includeNotes && isNotesEntitlementError(error) {
            includeNotes = false
            warnings.append("Notes key restricted by macOS entitlement; existing notes on surviving contact were left untouched.")
            do {
                let pair = try loadPair(notes: false)
                keepContact = pair.0
                removeContact = pair.1
            } catch {
                emitError("Failed to fetch contacts for merge: \(error.localizedDescription)", code: "fetch_error", hint: nil)
            }
        } else {
            emitError("Failed to fetch contacts for merge: \(error.localizedDescription)", code: "fetch_error", hint: nil)
        }
    }

    guard let kc = keepContact, let rc = removeContact else {
        emitError("Could not locate one or both contacts.", code: "not_found", hint: "Re-run 'contact-cleaner scan' to refresh contact IDs.")
    }

    guard let keepMutable = kc.mutableCopy() as? CNMutableContact,
          let removeMutable = rc.mutableCopy() as? CNMutableContact else {
        emitError("Unable to create mutable contact copies.", code: "internal_error", hint: nil)
    }

    let u = request.updated_fields
    if kc.isKeyAvailable(CNContactGivenNameKey) { keepMutable.givenName = u.first_name }
    if kc.isKeyAvailable(CNContactMiddleNameKey) { keepMutable.middleName = u.middle_name }
    if kc.isKeyAvailable(CNContactFamilyNameKey) { keepMutable.familyName = u.last_name }
    if kc.isKeyAvailable(CNContactNamePrefixKey) { keepMutable.namePrefix = u.name_prefix }
    if kc.isKeyAvailable(CNContactNameSuffixKey) { keepMutable.nameSuffix = u.name_suffix }
    if kc.isKeyAvailable(CNContactNicknameKey) { keepMutable.nickname = u.nickname }
    if kc.isKeyAvailable(CNContactOrganizationNameKey) { keepMutable.organizationName = u.company }
    if kc.isKeyAvailable(CNContactJobTitleKey) { keepMutable.jobTitle = u.job_title }
    if kc.isKeyAvailable(CNContactDepartmentNameKey) { keepMutable.departmentName = u.department }

    if kc.isKeyAvailable(CNContactPhoneNumbersKey) {
        keepMutable.phoneNumbers = u.phones.map { item in
            CNLabeledValue(label: mapRawLabel(item.label, defaultLabel: CNLabelPhoneNumberMobile), value: CNPhoneNumber(stringValue: item.value))
        }
    }
    if kc.isKeyAvailable(CNContactEmailAddressesKey) {
        keepMutable.emailAddresses = u.emails.map { item in
            CNLabeledValue(label: mapRawLabel(item.label, defaultLabel: CNLabelHome), value: item.value as NSString)
        }
    }
    if kc.isKeyAvailable(CNContactPostalAddressesKey) {
        keepMutable.postalAddresses = u.addresses.map { item in
            let addr = CNMutablePostalAddress()
            addr.street = item.street
            addr.city = item.city
            addr.state = item.state
            addr.postalCode = item.postal_code
            addr.country = item.country
            addr.isoCountryCode = item.iso_country_code
            return CNLabeledValue(label: mapRawLabel(item.label, defaultLabel: CNLabelHome), value: addr as CNPostalAddress)
        }
    }
    if kc.isKeyAvailable(CNContactBirthdayKey) {
        if let bday = u.birthday {
            var comps = DateComponents()
            if let y = bday.year { comps.year = y }
            comps.month = bday.month
            comps.day = bday.day
            keepMutable.birthday = comps
        } else {
            keepMutable.birthday = nil
        }
    }
    if kc.isKeyAvailable(CNContactUrlAddressesKey) {
        keepMutable.urlAddresses = u.urls.map { item in
            CNLabeledValue(label: mapRawLabel(item.label, defaultLabel: CNLabelURLAddressHomePage), value: item.value as NSString)
        }
    }
    if kc.isKeyAvailable(CNContactSocialProfilesKey) {
        keepMutable.socialProfiles = u.social_profiles.map { item in
            let profile = CNSocialProfile(urlString: item.url, username: item.username, userIdentifier: nil, service: item.service)
            return CNLabeledValue(label: mapRawLabel(item.label, defaultLabel: CNLabelOther), value: profile)
        }
    }
    // Crucial: macOS can silently omit CNContactNoteKey when the app lacks the notes entitlement,
    // which causes CNMutableContact.setNote(_:) to throw CNPropertyNotFetchedException.
    let canWriteNotes = includeNotes && (request.update_notes ?? true) && kc.isKeyAvailable(CNContactNoteKey)
    if canWriteNotes {
        if u.note != kc.note {
            keepMutable.note = u.note
        }
    } else if includeNotes {
        includeNotes = false
        warnings.append("Notes key was not available on the fetched contact (macOS entitlement restriction); existing notes were left untouched.")
    }

    let saveRequest = CNSaveRequest()
    saveRequest.update(keepMutable)
    saveRequest.delete(removeMutable)

    do {
        try store.execute(saveRequest)
        writeJSON(ActionResultPayload(
            ok: true,
            message: "Merged contacts successfully.",
            warnings: warnings,
            count: 1,
            notes_accessible: includeNotes
        ))
    } catch {
        let nsError = error as NSError
        if nsError.domain == NSCocoaErrorDomain && nsError.code == 134092 {
            emitError(
                "Contacts CoreData faulting error (NSCocoaErrorDomain 134092): likely caused by macOS restricting notes on this contact.",
                code: "notes_fault_134092",
                hint: "Falling back to Contacts app scripting bridge (osascript/JXA) when available."
            )
        }
        emitError("Failed to execute merge save request: \(error.localizedDescription)", code: "save_error", hint: "Your Contacts backup is safe. Verify the contact still exists and retry.")
    }

case "import-vcf":
    guard args.count >= 2 else {
        emitError("Missing vCard path for import-vcf.", code: "usage", hint: "Usage: contacts-bridge import-vcf <backup.vcf>")
    }
    let inputPath = args[1]
    if !ensureAuthorized(store: store, promptIfNeeded: true) {
        emitError("Access to Apple Contacts is not authorized.", code: "permission_denied", hint: permissionHint(), exitCode: 2)
    }
    do {
        let data = try Data(contentsOf: URL(fileURLWithPath: inputPath))
        let imported = try CNContactVCardSerialization.contacts(with: data)
        let saveRequest = CNSaveRequest()
        for contact in imported {
            if let mutable = contact.mutableCopy() as? CNMutableContact {
                saveRequest.add(mutable, toContainerWithIdentifier: nil)
            }
        }
        try store.execute(saveRequest)
        writeJSON(ActionResultPayload(
            ok: true,
            message: "Imported contacts from vCard backup.",
            warnings: ["vCard import adds contacts into your default container and does not automatically remove existing duplicates or revert iCloud changes transactionally."],
            count: imported.count,
            notes_accessible: nil
        ))
    } catch {
        emitError("Failed to import vCard backup: \(error.localizedDescription)", code: "import_error", hint: nil)
    }

default:
    emitError("Unknown subcommand: \(command)", code: "usage", hint: "Valid commands: status, check-permission, export-json, export-vcf <path>, apply-merge, import-vcf <path>")
}
